import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skills.trouter.scripts import trouter


class ConfigTests(unittest.TestCase):
    def test_load_api_key_prefers_environment_over_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_root = Path(tmp)
            (skill_root / ".env").write_text(
                "OPENROUTESERVICE_API_KEY=from-dotenv\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"OPENROUTESERVICE_API_KEY": "from-env"}, clear=False):
                self.assertEqual(trouter.load_api_key(skill_root), "from-env")

    def test_load_api_key_uses_dotenv_when_environment_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_root = Path(tmp)
            (skill_root / ".env").write_text(
                "OPENROUTESERVICE_API_KEY=from-dotenv\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(trouter.load_api_key(skill_root), "from-dotenv")

    def test_load_api_key_returns_none_when_unconfigured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(trouter.load_api_key(Path(tmp)))


class ProfileTests(unittest.TestCase):
    def test_profile_persists_durable_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile_path = Path(tmp) / "profile.json"
            profile = trouter.load_profile(profile_path)
            request = trouter.RouteRequest(
                activity="cycling",
                start_location="Bandung",
                duration_minutes=120,
                pois=["Dago"],
                intensity="hard",
                fitness_level="advanced",
            )

            updated = trouter.update_profile_from_request(
                profile,
                request,
                persist=True,
                profile_path=profile_path,
            )

            reloaded = trouter.load_profile(profile_path)
            self.assertEqual(updated.default_location, "Bandung")
            self.assertEqual(updated.preferred_activity, "cycling")
            self.assertEqual(updated.fitness_level, "advanced")
            self.assertEqual(updated.intensity_preference, "hard")
            self.assertEqual(updated.recent_pois, ["Dago"])
            self.assertEqual(reloaded.default_location, "Bandung")

    def test_profile_update_does_not_persist_one_off_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            profile_path = Path(tmp) / "profile.json"
            initial = trouter.UserProfile(default_location="Jakarta")
            trouter.save_profile(profile_path, initial)

            request = trouter.RouteRequest(
                activity="running",
                start_location="Bogor",
                duration_minutes=45,
                pois=["Botanical Garden"],
                intensity="easy",
                fitness_level="beginner",
            )

            updated = trouter.update_profile_from_request(
                trouter.load_profile(profile_path),
                request,
                persist=False,
                profile_path=profile_path,
            )

            reloaded = trouter.load_profile(profile_path)
            self.assertEqual(updated.default_location, "Jakarta")
            self.assertEqual(reloaded.default_location, "Jakarta")


class RequestNormalizationTests(unittest.TestCase):
    def test_build_request_uses_profile_defaults(self) -> None:
        profile = trouter.UserProfile(
            default_location="Bandung",
            preferred_activity="running",
            fitness_level="standard",
            intensity_preference="easy",
        )

        request = trouter.build_request(
            {
                "duration": "1h 30m",
                "pois": ["Gasibu"],
            },
            profile,
        )

        self.assertEqual(request.activity, "running")
        self.assertEqual(request.start_location, "Bandung")
        self.assertEqual(request.duration_minutes, 90)
        self.assertEqual(request.intensity, "easy")
        self.assertEqual(request.fitness_level, "standard")

    def test_build_request_requires_location_when_no_default_exists(self) -> None:
        with self.assertRaises(trouter.ClarificationNeeded) as ctx:
            trouter.build_request(
                {"activity": "cycling", "duration": "60"},
                trouter.UserProfile(),
            )

        self.assertIn("current location", str(ctx.exception).lower())


class PlanningTests(unittest.TestCase):
    def test_plan_route_drops_lower_priority_pois_when_time_is_tight(self) -> None:
        client = FakeOrsClient()
        request = trouter.RouteRequest(
            activity="cycling",
            start_location="Start",
            duration_minutes=60,
            pois=["POI 1", "POI 2", "POI 3"],
            intensity="standard",
            fitness_level="beginner",
        )

        plan = trouter.plan_route(request, client)

        self.assertEqual(plan.stop_order, ["POI 1"])
        self.assertEqual(plan.dropped_pois, ["POI 2", "POI 3"])
        self.assertIn("time", plan.rationale.lower())

    def test_plan_route_raises_for_ambiguous_geocoding(self) -> None:
        client = FakeOrsClient(ambiguous={"Unclear"})
        request = trouter.RouteRequest(
            activity="running",
            start_location="Start",
            duration_minutes=30,
            pois=["Unclear"],
            intensity="easy",
            fitness_level="beginner",
        )

        with self.assertRaises(trouter.ClarificationNeeded):
            trouter.plan_route(request, client)

    def test_render_summary_includes_gpx_path_and_dropped_pois(self) -> None:
        plan = trouter.RoutePlan(
            activity="cycling",
            start_location="Bandung",
            duration_minutes=75,
            distance_km=18.5,
            stop_order=["Dago", "Braga"],
            dropped_pois=["Lembang"],
            rationale="Dropped lower-priority POIs to fit the available time.",
            geometry=[[107.0, -6.9], [107.1, -6.91]],
        )

        summary = trouter.render_summary(plan, Path("/tmp/route.gpx"))

        self.assertIn("cycling", summary.lower())
        self.assertIn("/tmp/route.gpx", summary)
        self.assertIn("Lembang", summary)

    def test_export_gpx_writes_valid_track_points(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = trouter.RoutePlan(
                activity="running",
                start_location="Bandung",
                duration_minutes=30,
                distance_km=5.2,
                stop_order=["Gasibu"],
                dropped_pois=[],
                rationale="All requested stops fit.",
                geometry=[[107.0, -6.9], [107.1, -6.91]],
            )

            gpx_path = trouter.export_gpx(plan, Path(tmp))
            gpx_text = gpx_path.read_text(encoding="utf-8")

            self.assertIn("<gpx", gpx_text)
            self.assertIn("<trkpt lat=\"-6.9\" lon=\"107.0\">", gpx_text)
            self.assertEqual(gpx_path.suffix, ".gpx")


class SkillLayoutTests(unittest.TestCase):
    def test_skill_markdown_has_required_frontmatter(self) -> None:
        skill_path = Path(__file__).resolve().parents[1] / "SKILL.md"
        text = skill_path.read_text(encoding="utf-8")

        self.assertIn("name: trouter", text)
        self.assertIn("description:", text)

    def test_env_example_mentions_api_key(self) -> None:
        env_example = Path(__file__).resolve().parents[1] / ".env.example"
        text = env_example.read_text(encoding="utf-8")
        self.assertIn("OPENROUTESERVICE_API_KEY", text)


class FakeOrsClient:
    def __init__(self, ambiguous=None) -> None:
        self.ambiguous = ambiguous or set()

    def geocode(self, query: str):
        if query in self.ambiguous:
            return [
                trouter.GeoResult(query=f"{query} A", lat=-6.9, lon=107.0),
                trouter.GeoResult(query=f"{query} B", lat=-6.91, lon=107.01),
            ]

        return [trouter.GeoResult(query=query, lat=-6.9, lon=107.0)]

    def directions(self, activity: str, coordinates):
        return {
            "distance_m": 12000 * max(1, len(coordinates) - 1),
            "duration_s": 1500 * max(1, len(coordinates) - 1),
            "geometry": coordinates,
        }


if __name__ == "__main__":
    unittest.main()
