# Boxarr - Box Office Tracking for Radarr

<div align="center">
  <img src="src/web/static/boxar-logo.png" alt="Boxarr Logo" width="200"/>
  
  **Automatically track and add trending box office movies to your Radarr library**
  
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Docker](https://img.shields.io/badge/docker-ready-brightgreen.svg)](https://www.docker.com/)
[![Wiki](https://img.shields.io/badge/wiki-documentation-blue)](https://github.com/iongpt/boxarr/wiki)
</div>

---


Boxarr monitors weekly box office charts and seamlessly integrates with Radarr to ensure your media library always has what people want to watch. No more manual searching for popular movies - Boxarr handles it automatically.

## 🎯 Why Boxarr?

- **Stay Current** - The films people are watching now, in cinemas and, if you want, on streaming services
- **Save Time** - No more manually searching for and adding popular films  
- **Smart Automation** - Automatically add movies based on your preferences
- **Family Friendly** - Keep your media server stocked with what people actually want to watch

## 🤔 Why Not Seerr?

Seerr is excellent for request-based libraries where users actively request content. Boxarr serves a different purpose:

- **Automatic vs Request-Based**: Boxarr automatically adds mainstream hits without anyone having to request them
- **Box Office Focus**: Tracks actual commercial success, not just user requests
- **Zero User Interaction**: Works silently in the background, no user accounts or requests needed
- **Complementary Tool**: Use both! Seerr for specific requests, Boxarr for mainstream coverage

## 📋 Why Not Radarr Lists?

While Radarr lists are useful, Boxarr offers unique advantages:

- **Box Office = Mainstream Appeal**: Tracks movies with proven commercial success, ensuring broad appeal
- **Unbiased Selection**: Based on actual revenue data, not curator preferences or ratings
- **Weekly Updates**: Read from the published charts themselves every week, not from a list someone keeps by hand
- **You See Why**: Every film is shown with the chart, the place and the number that put it there
- **Historical Tracking**: Build a library of movies that were culturally significant at release

Boxarr adds films from published charts: box office first and, if you turn it on, what streaming services report as most watched.

## 📚 Documentation

**[View the full documentation in our Wiki](https://github.com/iongpt/boxarr/wiki)** for detailed guides, configuration options, and troubleshooting.

## ✨ Key Features

- **📊 [Weekly Box Office Tracking](https://github.com/iongpt/boxarr/wiki/Box-Office-Tracking)** - Automatically fetches the weekend's top movies from Box Office Mojo, for up to 5 regions at once
- **📺 [Streaming Hits](#streaming-hits)** - From version 2.5.0, optionally also lists new films from the weekly charts of Netflix, Prime Video, Apple TV and Nielsen
- **🔄 [Radarr Integration](https://github.com/iongpt/boxarr/wiki/Configuration-Guide#radarr-connection)** - Seamlessly checks and adds movies to your library
- **🗂️ [Genre‑Based Root Folders](https://github.com/iongpt/boxarr/wiki/Genre-Based-Root-Folders)** - Organize movies into folders by genre
- **⚡ [Auto-Add Movies](https://github.com/iongpt/boxarr/wiki/Configuration-Guide#automation-settings)** - Automatically add trending movies with smart filters
- **🔍 [Advanced Custom Filtering](https://github.com/iongpt/boxarr/wiki/Configuration-Guide#filter-settings)** - Fine-tune selections with genre, language and age rating filters, a minimum gross, and an option to skip re-releases
- **📅 [Scheduled Updates](https://github.com/iongpt/boxarr/wiki/Configuration-Guide#automation-settings)** - Runs weekly on your preferred schedule
- **🎨 [Beautiful Web UI](https://github.com/iongpt/boxarr/wiki/Home#-visual-tour)** - Clean, responsive interface for all devices
- **🚀 [Easy Setup](https://github.com/iongpt/boxarr/wiki/Initial-Setup)** - Simple web-based configuration wizard

## 📋 Requirements

- **Radarr** v3.0+ (required)
- **Docker** (recommended) or Python 3.10+
- Network access to Box Office Mojo, and to the streaming charts if you turn them on

## 🚀 Quick Start

### Docker (Recommended)

```bash
docker run -d \
  --name boxarr \
  -p 8888:8888 \
  -v /path/to/config:/config \
  ghcr.io/iongpt/boxarr:latest
```

Visit `http://localhost:8888` and follow the setup wizard.

### Docker Compose

```yaml
version: '3.8'

services:
  boxarr:
    image: ghcr.io/iongpt/boxarr:latest
    container_name: boxarr
    ports:
      - 8888:8888
    volumes:
      - ./config:/config
    restart: unless-stopped
    environment:
      - TZ=America/New_York  # Optional: Set your timezone
```

**[View full installation guide →](https://github.com/iongpt/boxarr/wiki/Installation-Guide)**

## ⚙️ Initial Setup

1. Open your browser to `http://localhost:8888`
2. Enter your Radarr URL and API key
3. Configure quality profiles and preferences
4. Save and start tracking!

**[View detailed setup guide →](https://github.com/iongpt/boxarr/wiki/Initial-Setup)**

## 📖 Configuration & Features

- **[Box Office Tracking](https://github.com/iongpt/boxarr/wiki/Box-Office-Tracking)** - How weekly tracking works
- **[Configuration Guide](https://github.com/iongpt/boxarr/wiki/Configuration-Guide)** - All settings explained
- **[Auto-Add Movies](https://github.com/iongpt/boxarr/wiki/Configuration-Guide#auto-add-movies)** - Automatic movie additions with filters
- **[Genre-Based Root Folders](https://github.com/iongpt/boxarr/wiki/Genre-Based-Root-Folders)** - Smart content organization
- **[API Reference](https://github.com/iongpt/boxarr/wiki/API-Reference)** - REST API documentation

## 🔧 Advanced Configuration

### Reverse Proxy Support

Boxarr can run behind reverse proxies (nginx, Traefik, Caddy) with custom URL base support.

```yaml
environment:
  - BOXARR_URL_BASE=boxarr  # Access at /boxarr/
```

**[View reverse proxy setup guide →](https://github.com/iongpt/boxarr/wiki/Configuration-Guide#reverse-proxy-configuration)**

### Box Office Regions & Timeout

By default Boxarr tracks the US & Canada domestic chart. Set a Box Office Mojo `area` code to follow a different region, or list up to 5 regions to track several at once, and tune the scraper timeout for slow connections. The setup page offers the same choice as a checkbox list.

```yaml
environment:
  - BOXARR_FEATURES_BOX_OFFICE_REGION=NL  # BOM area code (e.g. NL, DE, GB); empty = US & Canada domestic
  - BOXOFFICE_TIMEOUT=120                 # Box Office Mojo request timeout in seconds (default 120, range 5-600)
```

The region setting takes any of these forms; `domestic` stands for the US & Canada chart:

| Form | Example | Tracks |
|------|---------|--------|
| One code | `NL` | the Netherlands |
| Comma-separated | `domestic,DE` | US & Canada, then Germany |
| JSON list | `["NL","DE"]` | the Netherlands, then Germany |

In `local.yaml` the same setting is `boxarr.features.box_office_region`, as a single code or a YAML list (an unquoted `NO`, which YAML reads as `false`, is still taken as Norway).

With several regions:

- **At most 5 regions** are used; a longer list is cut off with a warning, and the setup page will not save more.
- **`box_office_limit` applies per region**: with a limit of 10 and 3 regions, up to 30 chart rows are read each week.
- Each week is **one combined list without duplicates**: a film that charted in several regions appears once. The weekly page also shows each region's own chart on its own tab.
- **`auto_add_limit` is one cap for the whole run**: at most X movies are added per run, across all your regions, in chart order. Films a filter or the ignore list skips, and films already in Radarr, do not count.
- **The minimum-gross filter** compares a film's best weekend gross across its regions.
- If a region cannot be fetched, the other regions are still saved: the failed region keeps the chart from the week's previous update when there is one, and the weekly page shows a notice for it. A week saved before multi-region support is left unchanged instead.

While `BOXARR_FEATURES_BOX_OFFICE_REGION` is set, it overrides `local.yaml` and the setup page shows the region picker locked.

### Streaming Hits

A film that goes straight to a streaming service never has a box office chart. From version 2.5.0, tick **Include streaming hits** in Settings, and Boxarr also lists new films from these charts. It is off by default.

```yaml
environment:
  - BOXARR_FEATURES_STREAMING_HITS=true
```

In `local.yaml` the same setting is `boxarr.features.streaming_hits`.

| Chart | What is listed | Number shown |
|-------|----------------|--------------|
| Netflix, worldwide Top 10 | Films with at least 10 million views that week | Views |
| Prime Video, worldwide Top 10 of its own films | Films in the top 5 | None published |
| Apple TV, US Top 10 | Films in the top 5 | None published |
| Nielsen, US Top 10 of streamed films | Films on services other than Netflix | Minutes watched |

- **Only new films**: released digitally in the 90 days before the list ends. Radarr says which film a title is; when that is not certain, the film is left out.
- **Cinema first**: films from the box office charts keep their places, and films found only on a streaming chart follow. The weekly page has one **Streaming** tab for them.
- **Auto-add** treats them like box office films, after them and within the same `auto_add_limit`. The minimum gross does not apply, because these charts have no gross.
- **Covered through Nielsen only**: HBO Max, Disney+, Hulu, Paramount+ (which now holds Showtime's films) and Peacock. Nielsen counts viewing in the US and publishes at least 11 days late, so a film shows up only once it is among the most watched there.
- **Not covered**: services that publish no chart and rarely reach Nielsen's, such as Shudder, Tubi, Mubi and Starz.
- **Past weeks**: only Netflix publishes older lists, and the scheduled update fills in one that Boxarr missed in the last four weeks. For the other charts, a past week keeps what was stored at the time.
- If a chart cannot be read, the rest of the week is still saved, films stored earlier stay, and the weekly page says so.

### API Access

Boxarr provides a REST API for integration and automation.

- **[Full API Reference →](https://github.com/iongpt/boxarr/wiki/API-Reference)**

## 📸 Screenshots

<table>
  <tr>
    <td align="center">
      <img src="docs/dashboard.png" width="400"/>
      <br><b>Dashboard View</b>
    </td>
    <td align="center">
      <img src="docs/week-view.png" width="400"/>
      <br><b>Weekly Box Office</b>
    </td>
  </tr>
</table>

## 🆘 Help & Support

- **[Documentation Wiki](https://github.com/iongpt/boxarr/wiki)** - Full documentation
- **[FAQ](https://github.com/iongpt/boxarr/wiki/FAQ)** - Frequently asked questions
- **[Troubleshooting Guide](https://github.com/iongpt/boxarr/wiki/Troubleshooting)** - Common issues and solutions
- **[GitHub Discussions](https://github.com/iongpt/boxarr/discussions)** - Community support
- **[Report Issues](https://github.com/iongpt/boxarr/issues)** - Bug reports and feature requests

## Contributing

We welcome contributions! Please see our [Contributing Guide](https://github.com/iongpt/boxarr/wiki/Contributing) for guidelines.

## License

GNU General Public License v3.0 - see [LICENSE](LICENSE) for details.

## Acknowledgments

- [Radarr](https://radarr.video/) for the excellent movie management platform
- [Box Office Mojo](https://www.boxofficemojo.com/) for box office data
- [Netflix](https://www.netflix.com/tudum/top10), [Prime Video](https://www.aboutamazon.com/), [Apple TV](https://tv.apple.com/) and [Nielsen](https://www.nielsen.com/data-center/top-ten/) for their published streaming charts
- The self-hosting community for inspiration and feedback

## Disclaimer

This project is not affiliated with Box Office Mojo, IMDb, Radarr, Netflix, Amazon, Apple, Nielsen, or any streaming service. It's an independent tool created for personal media management.

---

Made with ❤️ for the self-hosting community
