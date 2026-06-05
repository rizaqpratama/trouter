# OpenRouteService Notes

- Geocoding endpoint: `GET /geocode/search`
- Routing endpoint: `POST /v2/directions/{profile}/geojson`
- Activity profile mapping:
  - `cycling` -> `cycling-regular`
  - `running` -> `foot-running`
- Constraint rule for this skill:
  - prioritize the available time plus requested effort level
  - keep requested POIs in the user-supplied order
  - drop lower-priority POIs when the estimated route exceeds the budget
