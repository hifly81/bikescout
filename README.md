# BikeScout

### AI cycling route planner for MTB, gravel, road and e-bike riders

[![PyPI](https://img.shields.io/pypi/v/bikescout?color=2f855a)](https://pypi.org/project/bikescout/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-red.svg)](https://www.gnu.org/licenses/agpl-3.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://pypi.org/project/bikescout/)
[![GitHub stars](https://img.shields.io/github/stars/hifly81/bikescout?style=social)](https://github.com/hifly81/bikescout/stargazers)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](https://github.com/hifly81/bikescout/pulls)



**BikeScout turns map, weather and elevation data into a pre-ride briefing:** where to ride, what the surface will be like, how to set up the bike and when to go.

- **Route and surface intelligence.** Generates loops and A-to-B missions, then reports surface mix, gradient, climb categories and technical difficulty.
- **Conditions and timing.** Combines the short-term forecast, recent rain and soil drainage into a mud-risk estimate, a Go/No-Go verdict and the best ride window.
- **Setup and logistics.** Recommends tire pressure, estimates e-MTB battery drain, builds a nutrition and hydration plan, and finds route-adjacent Points of Interest (POIs).
- **Artifacts you can use.** Exports GPX, altimetry, tactical maps and race PDFs through MCP resources.

Use it from the **Streamlit planner** or from any **MCP client**: Claude Desktop, Cursor, Codex, Gemini, Windsurf or Cline.

**[Website](https://hifly81.github.io/bikescout/)** · **[Documentation](https://hifly81.github.io/bikescout/documentation/index.html)** · **[API reference](https://hifly81.github.io/bikescout/documentation/api-reference.html)** · **[Releases](https://github.com/hifly81/bikescout/releases)**

**If BikeScout saves you a bad ride, [star the repo](https://github.com/hifly81/bikescout/stargazers).** Stars help other riders and agent developers find it.

## Quickstart

**Requirements:** Python 3.10+ (or [`uv`](https://docs.astral.sh/uv/)) and a free [OpenRouteService API key](https://openrouteservice.org/dev/#/signup) from HeiGIT.

### Add BikeScout to an MCP client

Add this to the client configuration (Claude Desktop, Cursor, Codex, Gemini, Windsurf or Cline):

```json
{
  "mcpServers": {
    "bikescout": {
      "command": "uvx",
      "args": ["bikescout"],
      "env": {
        "ORS_API_KEY": "your_key"
      }
    }
  }
}
```

`uvx` downloads and runs the published package; the client starts the stdio server for you.

### Or install the package

```bash
pip install bikescout
echo 'ORS_API_KEY=your_key' > .env
bikescout
```

The `bikescout` command starts the MCP stdio server and waits for a client, so run it only when your host expects a stdio process.

`ORS_API_KEY` is required for routing, geocoding and POI requests. Weather, terrain and export analysis use open data and local processing.

**Prefer the GUI?** Clone the repository and run the Streamlit planner:

```bash
git clone https://github.com/hifly81/bikescout.git
cd bikescout
uv sync --extra test --extra dev
uv run streamlit run src/bikescout/app.py
```

On first launch the app asks you to create a local account; the Ride Log and rider knowledge are scoped to that account and stay on your machine.

Full setup, Docker, local GGUF models and client-specific configs: **[BikeScout documentation](https://hifly81.github.io/bikescout/documentation/index.html)**.

## What a mission looks like

Ask in natural language; BikeScout resolves coordinates, routes, analyzes and returns a structured briefing.

> "Plan a 30 km MTB loop near Castelli Romani. Avoid urban roads, check mud risk, recommend tire pressure and tell me the best window tomorrow."

The briefing includes route geometry, surface breakdown, elevation and climbs, weather and mud risk, a Go/No-Go verdict, mechanical setup, nutrition, POIs and export links.

## MCP tools

| Tool | What it does |
| :--- | :--- |
| `geocode_location` | Resolve a place name to coordinates. |
| `trail_scout` | Full mission with typed rider, bike and mission profiles. |
| `trail_scout_simple` | Unified orchestrator for scalar intents; the recommended entry point for agents. |
| `check_trail_weather` | Short-term tactical forecast for a location. |
| `ride_window_planner` | Best ride window for a duration, surface and date. |
| `hydration_scout` | Hydration and electrolyte plan. |
| `analyze_gpx_track` | Imported track and race audit. |

Resources: `bikescout://altimetry/{filename}`, `bikescout://maps/{filename}`, `bikescout://gpx/{filename}`, `bikescout://race/{filename}`.

### Local ground truth in MCP tools

MCP tools keep the same signatures, but they share the local rider calibration. When the server can bind an account — the signed-in Streamlit app, the `BIKESCOUT_USER` environment variable, or the only account in `~/.bikescout/ride_log.sqlite` — post-ride mud feedback for the matching area and soil makes `trail_scout`, `trail_scout_simple` and `ride_window_planner` more conservative. The app supplies the area hint; standalone clients match the nearest learned area/soil centroid within 10 km. Asphalt windows are never adjusted, explicit arguments still win, and no schema or model weights change.

## Demo

<p align="center">
  <a href="https://github.com/user-attachments/assets/edba3595-f711-45ef-9ada-ee1d41f11772">
    <img src="https://raw.githubusercontent.com/hifly81/bikescout/main/site/images/demo-poster.jpg" alt="Play the BikeScout demo" width="100%">
  </a>
</p>

## Example scenarios

BikeScout handles multi-step requests. It combines real-time data with cycling-specific analysis and returns a structured answer.

### Advanced planning (multi-tool)
* *"I'm at Monte Cavo, near Rome (Italy) with my MTB (29\" tires). Plan a 25 km loop. Check whether the terrain is compatible with my bike, verify the afternoon rain probability, and suggest a fraschetta for the finish. Use the Castelli Romani guide."*

### Bike setup and surface intelligence
* *"Check this route from Barcelona city center to El Prat. I'm on a road bike with 25 mm tires. Is it compatible? Give me the exact percentage of gravel versus asphalt."*

### Visual elevation and gradient analysis
* *"Plan a 40 km route starting from Bormio, Italy. Show the elevation profile with the exact gradients of the Stelvio climb. Highlight sections over 12% so I can manage my pacing."*
* *"Give me the terrain truth for this route: true ascent, maximum gradient, every significant climb with a FIETS category, and how confident you are in the elevation data."*

### Local expertise
* *"Use the Derby local guide to plan a road cycling route starting from Derby. I need at least 800 m of elevation gain. Also, recommend the correct tire pressure for high-altitude descents."*

### Quick technical checks
* *"Give me the safety checklist and calculate front/rear pressure for a 90 kg rider on 2.3\" tubeless tires (25 mm internal rims, DH casing) for a muddy S3 ride."*

### Post-ride analysis and terrain truth
* *"Analyze my ride from 2026-04-12. Compare my average speed with the mud risk at that time and tell me whether the terrain conditions explain the slow pace."*

### Local accounts and Ride Log

The Streamlit planner uses a local account stored only on your machine. Passwords are salted PBKDF2-HMAC-SHA256 hashes; nothing is sent to a server. Creating the first account deletes rides saved before accounts existed, so a new account starts clean.

Successful guided and chat missions are stored per account in `~/.bikescout/ride_log.sqlite`. Open the **Ride Log** tab to reopen a saved route, record post-ride feedback (route fit, effort, distance fit, terrain/weather, nutrition/hydration, battery use vs estimate on e-bikes, actual trail mud on off-road rides, a star rating and an optional note), export the snapshot as JSON, or delete it with confirmation. Chat Planner feedback is linked to the original Langfuse trace when tracing is enabled; feedback otherwise stays local.

The **Rider knowledge** panel in the sidebar shows the explainable defaults learned from your feedback: preferred difficulty, distance tolerance, fitness level, climb sensitivity, sweat rate, weather/mud sensitivity, e-bike battery use and mud ground truth, each with its rationale and sample count. Values are learned account-wide and then refined per bike type and ride area once enough local feedback exists; climb-heavy rides (about 20 m of ascent per kilometre or more) carry extra weight when you rated them too hard or too long. Mud ground truth is keyed by area and soil: when your own rides were wetter than forecast there, later plans lower the effective mud thresholds by one severity category for that area and soil, raise mud/traction/damage risk by one bounded step, cap confidence at low and add a conservative warning. The Go/No-Go planner raises the mud index to the same next-category floor and recomputes its score and verdict with the published cut-offs. The global TAEL coefficients and configured thresholds are unchanged, and explicit requests still win. The chat planner applies the learned difficulty, distance tolerance and fitness level to fresh missions, and passes the rest to the model as guarded defaults. Battery guidance only appears for e-bike missions. Guided-form values and any explicit request always win. Each learned value can be switched on or off on its own, and you can pause calibration or reset what was learned without deleting your rides. No model weights are trained.

## How BikeScout compares

BikeScout is built for **pre-ride tactical planning and route audit**. It complements route discovery, training logs and trail databases with deterministic, cycling-specific analysis.

| Platform | Typical focus | What BikeScout adds |
| :--- | :--- | :--- |
| **Komoot** | Route discovery and navigation | Weather-aware route planning, TAEL mud-risk heuristics, surface/S-scale context, tire pressure and setup guidance, nutrition planning, and exportable GPX/altimetry artifacts. |
| **Strava** | Activity tracking, social and training history | Pre-ride Go/No-Go window planning with forecast-bounded analysis dates (tomorrow to +5 days), plus GPX tactical audit with heuristic climb categorization, performance simulation and risk alerts. |
| **Ride with GPS** | Route planning and cue sheets | Terrain truth (distance, ascent, gradient, climb metrics), rider- and bike-aware recommendations, POI/logistics overlays, and structured tool outputs. |
| **Trailforks** | Trail maps and community condition reports | Route-specific planning context: weather window, mud/traction heuristics, surface/difficulty signals, and equipment/nutrition recommendations for the planned ride. |
| **Generic AI assistants** | General reasoning from text prompts | Grounded MCP tools with typed schemas, a local Streamlit planner/chat GUI, explicit uncertainty/assumption labels, and exportable artifacts (GPX, altimetry, map, race PDF MCP resource). |

> BikeScout is designed to work alongside these tools, not replace their social, navigation or community-history strengths.

## Contributing

Contributions are welcome: bug reports, feature requests, documentation fixes and focused pull requests.

1. **Report bugs.** Open an [issue](https://github.com/hifly81/bikescout/issues) with a description and steps to reproduce.
2. **Request features.** Open an issue to discuss the idea before implementing it.
3. **Open a pull request.** Fork the repository, create a feature branch (`git checkout -b feature/amazing-feature`), and make a focused change with clear commits.
   - If you touch Python under `src/`, run `uv run ruff check`, `uv run ruff format --check`, `uv run pyright` and `uv run pytest --cov=src/bikescout --cov-fail-under=80` before opening the PR.
   - Discuss changes to public MCP tool signatures, tool names or Streamlit session keys in an issue first.
   - Keep code comments in English.

### Coding standards

- Follow [PEP 8](https://peps.python.org/pep-0008/) for Python code.
- Document new tools and schema changes in `site/documentation/api-reference.html`, with tests.
- Keep comments in English for international collaboration.

*By contributing, you agree that your contributions will be licensed under the project's AGPLv3 License.*

## License and data attributions

### Software license

This project is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**. See the [LICENSE](LICENSE) file for details.

#### Why AGPLv3?

BikeScout contains proprietary-grade tactical logic (such as the TAEL® Mud Reservoir Model). The AGPLv3 ensures that:

- **Transparency:** any modified version of BikeScout used to provide a service over a network must make its full source code available to the community.
- **Integrity:** the core tactical intelligence remains open and collaborative, preventing closed-source commercial hijacking of the platform's algorithms.

### Data sources and credits

BikeScout aggregates data from several open providers. Users of this server must adhere to their respective terms:

* **Routing and map data:** provided by [OpenRouteService](https://openrouteservice.org/) by HeiGIT.
* **Geospatial and geocoding data:** © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, available under the [Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/). Geocoding service powered by [Nominatim](https://nominatim.org/).
* **Weather forecasts:** powered by [Open-Meteo](https://open-meteo.com/), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

---

**Found BikeScout useful? [Star the repository](https://github.com/hifly81/bikescout/stargazers) and share it with your riding group.**

<!-- mcp-name: io.github.hifly81/bikescout -->
