---
name: trouter
description: Plan cycling or running routes with OpenRouteService, reuse saved preferences, and export a GPX artifact.
compatibility:
  tools: local-shell
  runtime: python3
  network: required
---

# Trouter

Use this skill when the user asks for `/trouter` route planning.

Inputs:
- `activity`: `cycling` or `running`
- `current_location`: explicit location first, otherwise the saved default
- `duration`: any minute or `1h 30m` style budget
- `pois`: optional list of desired places to visit
- `intensity`: `easy`, `standard`, or `hard`
- `fitness_level`: `beginner`, `standard`, or `advanced`

Behavior:
1. Read the OpenRouteService API key from `OPENROUTESERVICE_API_KEY` or `skills/trouter/.env`.
2. Load durable preferences from `skills/trouter/assets/profile.json`.
3. If location or ambiguous places need clarification, ask before routing.
4. Prefer fitting the route inside the time and effort budget over visiting every requested POI.
5. Return a readable summary and a GPX file path for device import.

Run:

```bash
python3 skills/trouter/scripts/trouter.py --input-file /tmp/trouter-request.json
```

The script prints structured JSON with the summary, chosen stops, dropped POIs, and the GPX artifact path.
