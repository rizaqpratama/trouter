from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence


VALID_ACTIVITIES = {"cycling", "running"}
VALID_INTENSITIES = {"easy", "standard", "hard"}
VALID_FITNESS_LEVELS = {"beginner", "standard", "advanced"}
PROFILE_PATH = Path(__file__).resolve().parents[1] / "assets" / "profile.json"
ARTIFACTS_DIR = Path(__file__).resolve().parents[1] / "artifacts"
DEFAULT_PROFILE = {
    "default_location": None,
    "preferred_activity": None,
    "usual_duration_minutes": None,
    "fitness_level": None,
    "intensity_preference": None,
    "recent_pois": [],
}
PACE_FACTORS = {
    ("beginner", "easy"): 0.75,
    ("beginner", "standard"): 0.9,
    ("beginner", "hard"): 1.0,
    ("standard", "easy"): 0.9,
    ("standard", "standard"): 1.0,
    ("standard", "hard"): 1.15,
    ("advanced", "easy"): 1.0,
    ("advanced", "standard"): 1.2,
    ("advanced", "hard"): 1.35,
}
MAX_RECENT_POIS = 5


class TrouterError(Exception):
    pass


class ClarificationNeeded(TrouterError):
    pass


class ConfigurationError(TrouterError):
    pass


@dataclass
class UserProfile:
    default_location: Optional[str] = None
    preferred_activity: Optional[str] = None
    usual_duration_minutes: Optional[int] = None
    fitness_level: Optional[str] = None
    intensity_preference: Optional[str] = None
    recent_pois: List[str] = field(default_factory=list)


@dataclass
class RouteRequest:
    activity: str
    start_location: str
    duration_minutes: int
    pois: List[str]
    intensity: str
    fitness_level: str


@dataclass
class GeoResult:
    query: str
    lat: float
    lon: float


@dataclass
class RoutePlan:
    activity: str
    start_location: str
    duration_minutes: int
    distance_km: float
    stop_order: List[str]
    dropped_pois: List[str]
    rationale: str
    geometry: List[List[float]]


def load_api_key(skill_root: Path) -> Optional[str]:
    env_value = os.environ.get("OPENROUTESERVICE_API_KEY")
    if env_value:
        return env_value.strip()

    env_path = skill_root / ".env"
    if not env_path.exists():
        return None

    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if key.strip() == "OPENROUTESERVICE_API_KEY":
            return value.strip().strip("\"'")

    return None


def load_profile(profile_path: Path = PROFILE_PATH) -> UserProfile:
    if not profile_path.exists():
        return UserProfile()

    data = json.loads(profile_path.read_text(encoding="utf-8"))
    merged = {**DEFAULT_PROFILE, **data}
    return UserProfile(**merged)


def save_profile(profile_path: Path, profile: UserProfile) -> None:
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(
        json.dumps(asdict(profile), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def update_profile_from_request(
    profile: UserProfile,
    request: RouteRequest,
    *,
    persist: bool,
    profile_path: Path = PROFILE_PATH,
) -> UserProfile:
    if not persist:
        return UserProfile(**asdict(profile))

    updated = UserProfile(**asdict(profile))
    updated.default_location = request.start_location
    updated.preferred_activity = request.activity
    updated.usual_duration_minutes = request.duration_minutes
    updated.fitness_level = request.fitness_level
    updated.intensity_preference = request.intensity
    merged_pois = [*request.pois, *updated.recent_pois]
    deduped = []
    for poi in merged_pois:
        if poi not in deduped:
            deduped.append(poi)
    updated.recent_pois = deduped[:MAX_RECENT_POIS]
    save_profile(profile_path, updated)
    return updated


def build_request(payload: Dict[str, Any], profile: UserProfile) -> RouteRequest:
    activity = str(payload.get("activity") or profile.preferred_activity or "cycling").lower()
    if activity not in VALID_ACTIVITIES:
        raise ClarificationNeeded("Please choose either cycling or running.")

    start_location = payload.get("current_location") or payload.get("location") or profile.default_location
    if not start_location:
        raise ClarificationNeeded("I need your current location before I can plan a route.")

    duration_minutes = parse_duration_minutes(payload.get("duration") or profile.usual_duration_minutes)
    if duration_minutes <= 0:
        raise ClarificationNeeded("I need a positive time budget in minutes.")

    pois = normalize_pois(payload.get("pois"))
    intensity = str(payload.get("intensity") or profile.intensity_preference or "standard").lower()
    if intensity not in VALID_INTENSITIES:
        raise ClarificationNeeded("Intensity must be easy, standard, or hard.")

    fitness_level = str(payload.get("fitness_level") or profile.fitness_level or "standard").lower()
    if fitness_level not in VALID_FITNESS_LEVELS:
        raise ClarificationNeeded("Fitness level must be beginner, standard, or advanced.")

    return RouteRequest(
        activity=activity,
        start_location=str(start_location),
        duration_minutes=duration_minutes,
        pois=pois,
        intensity=intensity,
        fitness_level=fitness_level,
    )


def parse_duration_minutes(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if value is None:
        return 0

    text = str(value).strip().lower()
    if text.isdigit():
        return int(text)

    hours = re.search(r"(\d+)\s*h", text)
    minutes = re.search(r"(\d+)\s*m", text)
    total = 0
    if hours:
        total += int(hours.group(1)) * 60
    if minutes:
        total += int(minutes.group(1))
    if total:
        return total

    raise ClarificationNeeded("I could not understand the requested duration.")


def normalize_pois(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(part).strip() for part in value if str(part).strip()]


class OrsClient:
    def __init__(self, api_key: str, base_url: str = "https://api.openrouteservice.org") -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    def geocode(self, query: str) -> List[GeoResult]:
        params = urllib.parse.urlencode({"api_key": self.api_key, "text": query, "size": 3})
        data = self._get_json(f"/geocode/search?{params}")
        features = data.get("features", [])
        results = []
        for feature in features:
            coords = feature.get("geometry", {}).get("coordinates", [])
            label = feature.get("properties", {}).get("label") or query
            if len(coords) == 2:
                results.append(GeoResult(query=label, lon=float(coords[0]), lat=float(coords[1])))
        return results

    def directions(self, activity: str, coordinates: Sequence[Sequence[float]]) -> Dict[str, Any]:
        profile = profile_for_activity(activity)
        payload = json.dumps({"coordinates": coordinates}).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/v2/directions/{profile}/geojson",
            data=payload,
            headers={
                "Authorization": self.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TrouterError(f"OpenRouteService directions request failed: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise TrouterError(f"Unable to reach OpenRouteService: {exc.reason}") from exc

        features = data.get("features", [])
        if not features:
            raise TrouterError("OpenRouteService did not return a route.")
        feature = features[0]
        summary = feature.get("properties", {}).get("summary", {})
        geometry = feature.get("geometry", {}).get("coordinates", [])
        return {
            "distance_m": float(summary.get("distance", 0.0)),
            "duration_s": float(summary.get("duration", 0.0)),
            "geometry": geometry,
        }

    def _get_json(self, path: str) -> Dict[str, Any]:
        request = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        try:
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TrouterError(f"OpenRouteService geocoding request failed: {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise TrouterError(f"Unable to reach OpenRouteService: {exc.reason}") from exc


def profile_for_activity(activity: str) -> str:
    if activity == "cycling":
        return "cycling-regular"
    return "foot-running"


def plan_route(request: RouteRequest, client: Any) -> RoutePlan:
    start = resolve_single_location(client, request.start_location)
    poi_results = []
    for poi in request.pois:
        poi_results.append((poi, resolve_single_location(client, poi)))

    allowed_seconds = request.duration_minutes * 60 * effort_multiplier(request.fitness_level, request.intensity)
    selected: List[tuple[str, GeoResult]] = []
    dropped: List[str] = []
    final_route = client.directions(request.activity, [[start.lon, start.lat]])

    for poi_name, geo in poi_results:
        coordinates = [[start.lon, start.lat], *[[item.lon, item.lat] for _, item in selected], [geo.lon, geo.lat], [start.lon, start.lat]]
        candidate = client.directions(request.activity, coordinates)
        if candidate["duration_s"] <= allowed_seconds:
            selected.append((poi_name, geo))
            final_route = candidate
        else:
            dropped.append(poi_name)

    if selected:
        stop_order = [name for name, _ in selected]
        rationale = "Dropped lower-priority POIs to fit the available time and effort budget." if dropped else "All requested stops fit the available time and effort budget."
    else:
        stop_order = []
        rationale = "No requested POIs fit the available time and effort budget, so the route stays near the start." if dropped else "Built a start-and-return route from the requested location."

    return RoutePlan(
        activity=request.activity,
        start_location=request.start_location,
        duration_minutes=request.duration_minutes,
        distance_km=round(float(final_route["distance_m"]) / 1000, 1),
        stop_order=stop_order,
        dropped_pois=dropped,
        rationale=rationale,
        geometry=[list(point) for point in final_route["geometry"]],
    )


def resolve_single_location(client: Any, query: str) -> GeoResult:
    results = client.geocode(query)
    if not results:
        raise ClarificationNeeded(f"I could not find a location for '{query}'.")
    if len(results) > 1:
        raise ClarificationNeeded(f"'{query}' is ambiguous. Please be more specific.")
    return results[0]


def effort_multiplier(fitness_level: str, intensity: str) -> float:
    return PACE_FACTORS[(fitness_level, intensity)]


def export_gpx(plan: RoutePlan, output_dir: Path = ARTIFACTS_DIR) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    gpx_path = output_dir / f"trouter-{plan.activity}-{timestamp}.gpx"
    track_points = "\n".join(
        f'      <trkpt lat="{lat}" lon="{lon}"></trkpt>' for lon, lat in plan.geometry
    )
    gpx_text = (
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
        "<gpx version=\"1.1\" creator=\"trouter\" xmlns=\"http://www.topografix.com/GPX/1/1\">\n"
        "  <trk>\n"
        f"    <name>{plan.activity.title()} route from {escape_xml(plan.start_location)}</name>\n"
        "    <trkseg>\n"
        f"{track_points}\n"
        "    </trkseg>\n"
        "  </trk>\n"
        "</gpx>\n"
    )
    gpx_path.write_text(gpx_text, encoding="utf-8")
    return gpx_path


def escape_xml(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def render_summary(plan: RoutePlan, gpx_path: Optional[Path]) -> str:
    stops = ", ".join(plan.stop_order) if plan.stop_order else "No intermediate stops"
    dropped = ", ".join(plan.dropped_pois) if plan.dropped_pois else "None"
    gpx_line = str(gpx_path) if gpx_path else "GPX export unavailable"
    return (
        f"Activity: {plan.activity}\n"
        f"Start: {plan.start_location}\n"
        f"Time budget: {plan.duration_minutes} minutes\n"
        f"Estimated distance: {plan.distance_km:.1f} km\n"
        f"Stop order: {stops}\n"
        f"Dropped POIs: {dropped}\n"
        f"Rationale: {plan.rationale}\n"
        f"GPX: {gpx_line}"
    )


def run(payload: Dict[str, Any], *, skill_root: Optional[Path] = None) -> Dict[str, Any]:
    resolved_skill_root = skill_root or Path(__file__).resolve().parents[1]
    api_key = load_api_key(resolved_skill_root)
    if not api_key:
        raise ConfigurationError(
            "Missing OpenRouteService API key. Set OPENROUTESERVICE_API_KEY or add it to skills/trouter/.env."
        )

    profile_path = resolved_skill_root / "assets" / "profile.json"
    profile = load_profile(profile_path)
    request = build_request(payload, profile)
    client = OrsClient(api_key)
    plan = plan_route(request, client)

    updated_profile = update_profile_from_request(
        profile,
        request,
        persist=bool(payload.get("save_profile", True)),
        profile_path=profile_path,
    )
    _ = updated_profile

    try:
        gpx_path = export_gpx(plan, resolved_skill_root / "artifacts")
    except OSError as exc:
        gpx_path = None
        export_error = str(exc)
    else:
        export_error = None

    return {
        "request": asdict(request),
        "plan": asdict(plan),
        "summary": render_summary(plan, gpx_path),
        "gpx_path": str(gpx_path) if gpx_path else None,
        "gpx_error": export_error,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Plan cycling or running routes with OpenRouteService.")
    parser.add_argument("--input", help="JSON request payload.")
    parser.add_argument("--input-file", help="Path to a JSON request payload.")
    args = parser.parse_args(argv)

    if not args.input and not args.input_file:
        raise SystemExit("Provide --input or --input-file with a JSON request.")

    if args.input_file:
        payload = json.loads(Path(args.input_file).read_text(encoding="utf-8"))
    else:
        payload = json.loads(args.input)

    try:
        result = run(payload)
    except TrouterError as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, indent=2))
        return 1

    print(json.dumps({"status": "ok", **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
