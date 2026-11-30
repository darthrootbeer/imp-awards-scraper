# IMP Awards Scraper

**Version:** 1.4.0  
**Repository:** [https://github.com/darthrootbeer/imp-awards-scraper](https://github.com/darthrootbeer/imp-awards-scraper)

A Python tool for downloading high-resolution movie posters from [IMP Awards](http://www.impawards.com).

> **Why it's here:** a personal automation project I use every day. A scheduled GitHub Actions job checks for new posters, filters them by genre, and emails me a daily digest, with no hands on it.

## Overview

This tool automatically identifies and downloads the highest resolution version available for movie posters on IMP Awards. It prioritizes XXLG resolution over XLG, and skips posters that don't have either.

**Perfect for automated bulk downloads** - Command-line mode runs fully automated with genre filtering, multi-page processing, and detailed progress tracking.

## Features

- **TMDb API Integration**: Uses The Movie Database API to fetch accurate genre information
- **Genre Blocklist**: Automatically filter out unwanted genres (Horror, Romance, etc.)
- **Genre Filtering**: Filter by specific genres using AND logic (`--genre Animation --genre Family`)
- **Resolution Control**: Configure which sizes to download (XXXLG, XXLG, XLG, LG)
- **Duplicate Detection**: Automatically skips already-downloaded files (resume interrupted downloads)
- **IMDb ID Detection**: Automatically extracts IMDb ID from poster pages
- **Smart Resolution Selection**: Downloads highest enabled and available resolution
- **Email Digest Automation**: Builds daily email summaries of new posters with state tracking
- **Movie Collection Mode**: Grab every variant poster for a specific movie in one run
- **Movie Metadata Tracking**: Persists movie-level details (genres, release date, poster inventory) for future filtering
- **Interactive Confirmation**: Shows genre info and asks before downloading
- **Flat Directory Structure**: All posters in single downloads/ folder with year prefix
- **Clean Filenames**: Includes year, poster name, resolution type, and dimensions

## Installation

### Option A: Automated Installer (recommended)

```bash
python3 scripts/install.py
```

The installer will:

- Create a project-specific virtual environment and install dependencies
- Collect your TMDb and email credentials and write them to `.env`
- Create the persistent `movie_metadata.json` store (if missing)
- Generate a reusable digest runner script (`scripts/run_email_digest.sh`)
- Optionally schedule the daily email digest using `crontab`

Run the script again at any time to update credentials or scheduling.

### Option B: Manual Setup

### 1. Clone the repository

```bash
git clone https://github.com/darthrootbeer/imp-awards-scraper.git
cd imp-awards-scraper
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Get a free TMDb API key

- Create an account at [https://www.themoviedb.org/](https://www.themoviedb.org/)
- Go to Settings → API → Request API Key
- Choose "Developer" and fill out the form
- Copy your API key

### 4. Set your API key

#### Option A: Using .env file

Create a `.env` file in the project directory:

```bash
echo 'TMDB_API_KEY=your_api_key_here' > .env
```

The script will automatically load it.

#### Option B: Environment variable

For current session:

```bash
export TMDB_API_KEY="your_api_key_here"
```

Or add to your shell profile (`~/.zshrc`, `~/.bashrc`, etc.):

```bash
echo 'export TMDB_API_KEY="your_api_key_here"' >> ~/.zshrc
source ~/.zshrc
```

## Usage

### Command-Line Mode (Fully Automated)

Use command-line arguments for fully automated processing with **no interactive prompts**:

```bash
# Download all recent additions (latest page only)
python poster_downloader.py --latest

# Download from the last 5 recent pages (~250 posters)
python poster_downloader.py --latest --pages 5

# Download all posters from a specific year
python poster_downloader.py --year 2024

# Clear downloads folder and start fresh
python poster_downloader.py --startfresh --year 2024

# Filter by genre (only Animation movies from 2024)
python poster_downloader.py --year 2024 --genre Animation

# Filter by multiple genres (movies that are BOTH Romance AND Comedy from 2021)
python poster_downloader.py --year 2021 --genre Romance --genre Comedy

# Combine everything: Last 10 pages, only Animation + Family movies
python poster_downloader.py --latest --pages 10 --genre Animation --genre Family

# Clear and rebuild entire 2024 collection from scratch
python poster_downloader.py --startfresh --year 2024

# Email digest of posters added since the last run (scan up to 5 pages)
python poster_downloader.py --email-digest --digest-pages 5

# Download every poster variant for a specific movie
python poster_downloader.py --movie 2025/tron_ares.html
```

All command-line modes automatically:

- Run fully automated (no confirmation prompts)
- Apply genre blocklist filtering (blocks unwanted genres)
- Apply genre filter if specified (requires ALL specified genres)
- Use XXLG > XLG resolution priority
- Show progress and final statistics

**Duplicate Detection:**

By default, the script skips files that have already been downloaded:

- Checks if file exists before downloading
- Shows "✓ Already downloaded" message
- Statistics separate new downloads from existing files
- Allows resuming interrupted batch downloads
- Example: Run `--latest` multiple times, only new posters downloaded

**Start Fresh Option:**

Use `--startfresh` to disable duplicate detection and clear everything:

- Deletes entire `downloads/` directory
- Disables duplicate checking for this run
- Re-downloads everything from scratch
- Useful for rebuilding collections
- Example: `--startfresh --year 2024` clears everything then downloads all 2024 posters

**Multi-Page Processing:**

The `--pages` option works with `--latest` to process multiple archive pages:

- Each recent page has ~36-50 posters
- Pages are processed in chronological order (newest to oldest)
- Navigation follows the "older" links automatically
- Example: `--latest --pages=10` processes ~374 posters across 10 pages

### Key Command-Line Flags

- `--latest` – Process the most recent additions page (use with `--pages` for deeper scans)
- `--year YYYY` – Download all posters for a specific year
- `--movie PATH_OR_URL` – Download every poster variant for a specific movie (e.g., `2025/tron_ares.html`)
- `--genre NAME` – Apply AND filtering for one or more genres
- `--startfresh` – Clear downloads and disable duplicate detection for this run
- `--email-digest` – Send an email digest of posters added since the last digest
- `--digest-pages N` – Limit how deep the digest crawl goes (default: 5 pages)
- `--digest-test` – Prefix digest email subjects with `[TEST]`

### Interactive Menu Mode

Run without arguments to see the menu:

```bash
python poster_downloader.py
```

**Menu Options:**

**1. Process recent additions** - Downloads all posters from the latest additions page  
**2. Download single poster** - Downloads one specific poster by URL  
**3. Download all posters for a year** - Enter year when prompted  
**4. Download all posters for a movie** - Enter movie path or URL (e.g., `2025/tron_ares.html`)

### Command-Line Examples

#### Download Recent Additions

```bash
python poster_downloader.py --latest
```

Automatically processes all posters from `http://www.impawards.com/archives/latest.html`

#### Download All Posters from 2024

```bash
python poster_downloader.py --year 2024
```

Processes all 2,135+ posters from 2024 (filtered by your genre blocklist)

#### Download Every Poster for a Movie

```bash
python poster_downloader.py --movie 2025/tron_ares.html
```

Finds the base movie page, discovers every variant (ver2, ver3, …), and downloads each poster using your existing genre and resolution settings.

**Example:**

```text
Fetching recent additions from: http://www.impawards.com/archives/latest.html
✓ Found 50 posters on recent additions page

Ready to process 50 posters from recent additions
Posters will be filtered by your genre blocklist settings

Continue with batch processing? (yes/no): yes

============================================================
Starting batch processing...
============================================================

[1/50] Processing: http://www.impawards.com/2025/predator_badlands_ver12.html
✓ XXLG available: 2025x3000
Downloading...
✓ Saved to: downloads/2025/predator_badlands/predator_badlands_ver12_XXLG_2025x3000.jpg

[2/50] Processing: http://www.impawards.com/2025/shark_night_3d_ver5.html
✗ BLOCKED: Movie contains blocked genre(s): Horror
...

============================================================
BATCH PROCESSING COMPLETE
============================================================
Total posters:    50
Downloaded:       35
Skipped:          10
Errors:           0
============================================================
```

### Interactive Mode Examples

#### Batch Process Recent Additions

Choose option 1 from the menu.

#### Single Poster Download

Choose option 2 from the menu. **Example session:**

```text
Enter poster page URL: http://www.impawards.com/2025/tron_ares.html

Fetching poster page: http://www.impawards.com/2025/tron_ares.html
✓ Found IMDb URL: https://www.imdb.com/title/tt6604188
  Fetching genre data from TMDb...
✓ Genres: Science Fiction, Adventure, Action

Movie: Tron: Ares
Year: 2025
Poster: #1
✓ XXLG available: 2025x3000

Proceed with download? (yes/no): yes
Downloading: http://www.impawards.com/2025/posters/tron_ares_xxlg.jpg
✓ Saved to: downloads/2025/tron_ares/tron_ares_XXLG_2025x3000.jpg (1,130,350 bytes)

✓ Download complete!
```

This downloads the poster to:

```text
downloads/2025_tron_ares_XXLG_2025x3000.jpg
```

File naming pattern: `{year}_{base_name}_{SIZE}_{dimensions}.jpg`

## Configuration

All configuration is now in a single, easy-to-edit file: **`config.yaml`**

### Unified Configuration (`config.yaml`)

Edit `config.yaml` to control all aspects of the application:

- **Genre Filtering** - Block unwanted genres (set `allow: false`)
- **Resolution Control** - Choose which sizes to download (XXXLG, XXLG, XLG, LG)
- **Email Settings** - Configure email digest behavior (size limits, thumbnail quality, etc.)
- **HTTP/Request Settings** - Adjust timeouts and retry behavior
- **Digest Settings** - Control default pages and history limits
- **Automation Schedule** - Enable/disable automation and control which days it runs
- **Site Settings** - IMP Awards website URLs (rarely need to change)

#### Genre Filtering Example

```yaml
genres:
  Horror:
    allow: false  # Block horror movies
  Romance:
    allow: false  # Block romance movies
```

When a movie matches ANY blocked genre, it's automatically skipped.

#### Resolution Control Example

```yaml
resolutions:
  XXXLG:
    allow: true   # Extra-extra-extra large (rare)
  XXLG:
    allow: true   # Extra-extra large (common)
  XLG:
    allow: true   # Extra large (fallback)
  LG:
    allow: false  # Standard size (too low quality)
```

Script downloads highest enabled and available resolution.

#### Automation Schedule Example

```yaml
schedule:
  enabled: true  # Set to false to disable automation
  days_of_week:
    monday: true
    tuesday: true
    wednesday: true
    thursday: true
    friday: true
    saturday: false  # Skip weekends
    sunday: false
  preferred_time: "08:00"  # Informational only
```

The automation system checks this configuration before running. If `enabled: false` or today's day is disabled, execution is skipped.

**Note:** Secrets (API keys, passwords) are stored in `.env` file for security. See `.env.example` for required environment variables.

See [GENRE_BLOCKLIST.md](GENRE_BLOCKLIST.md) and [RESOLUTION_CONFIG.md](RESOLUTION_CONFIG.md) for detailed guides on specific features.

### Movie Metadata (`movie_metadata.json`)

Automatically maintained JSON database that tracks each movie's title, unique identifier (TMDb/IMDb fallback), release date, genres, and every downloaded poster variant with local file paths.
Used for future filtering/browsing features—no manual edits required.

## How It Works

1. **Prompt** - Asks you to enter a poster page URL
2. **IMDb Detection** - Extracts the IMDb ID from the poster page
3. **TMDb Lookup** - Fetches genre information from TMDb API using the IMDb ID
4. **Genre Filter** - Checks genres against your blocklist (auto-skips if blocked)
5. **Parse** - Extracts movie information and available resolution links
6. **Display Genres** - Shows the movie's genres from TMDb
7. **Prioritize** - Looks for XXLG version first, then XLG as fallback
8. **Confirm** - Asks if you want to proceed with the download (yes/no)
9. **Download** - If confirmed, downloads the highest available resolution to an organized folder structure
10. **Skip** - If genres blocked, resolution unavailable, or you decline, the poster is skipped

### Email Digest Workflow

1. **State Tracking** – `digest_state.json` records poster URLs that were emailed, skipped on purpose (blocked genre), or are waiting to be retried.
2. **Crawl Latest Pages** – The crawler reads every page up to the `--digest-pages` limit (default 5) and skips posters it has already handled. It does not stop at the first known poster, because the site sometimes re-lists older posters near the top.
3. **Genre Backups** – If TMDb has no genres for a movie, the digest asks MDBList (`MDBLIST_API_KEY`). If that fails too, Claude looks at the poster (`claude` command plus `CLAUDE_CODE_OAUTH_TOKEN`) and blocks it if it looks like horror. Anything still unclear is sent with a "Genre unknown" tag.
3a. **Skip Older Films** – Posters for movies released before the current year are skipped (`skip_older_releases` in `config.yaml`), so reissue posters for old films stay out of the email.
4. **Retry** – A poster with no large size yet, or one that hit a network error, is retried every run for `retry_days` (default 7). On the last try it is sent at the best size available, marked as small.
5. **Download & Reuse** – Posters are downloaded or reused from disk using the same resolution and genre rules as standard downloads.
6. **Digest Email** – `email_sender.py` measures each real thumbnail and splits the digest into as many emails as needed to stay under `max_size_mb` (default 20, never above 22, since Gmail rejects messages over 25 MB). Each movie gets one card with its new posters side by side, a plain-language release date ("Out in 4 days"), genres, a "First poster" tag and links. The email supports dark mode in Apple Mail.
7. **State Update** – Only posters actually emailed are recorded as sent. If one email fails, the others still go out and the unsent posters are picked up on the next run.
8. **Schedule** – Gojira starts the GitHub workflow at 8:00 AM Eastern. A late-morning GitHub schedule is a backup that exits at once if the digest already ran that day.

## Resolution Priority (Configurable)

Priority order (highest to lowest):

1. **XXXLG** - Extra-extra-extra large (3000x4500+) - Very rare
2. **XXLG** - Extra-extra large (2025x3000) - Most common high-res
3. **XLG** - Extra large (1013x1500) - Common fallback
4. **LG** - Large standard (675x1000) - Lower quality

Default: XXXLG, XXLG, and XLG enabled. LG disabled.

Configure in `config.yaml` under the `resolutions` section to change which sizes to download.

## Project Structure

```text
imp-awards-scraper/
├── poster_downloader.py       # Main downloader script
├── schedule_checker.py        # Schedule validation for automation
├── email_sender.py            # Email digest functionality
├── digest_tracker.py          # State tracking for email digests
├── requirements.txt           # Python dependencies
├── config.yaml                # Unified configuration (all settings)
├── .env                       # Secrets (API keys, passwords) - not in git
├── downloads/                 # Downloaded posters (flat structure)
│   ├── 2025_tron_ares_XXLG_2025x3000.jpg
│   ├── 2024_dune_ver2_XXLG_2024x3000.jpg
│   └── 2021_movie_name_XLG_1080x1350.jpg
├── scripts/
│   ├── install.py             # Automated setup script
│   └── run_email_digest.sh    # Email digest runner
└── [documentation files]
```

## Requirements

- Python 3.7+
- requests
- beautifulsoup4
- lxml
- python-dotenv
- pyyaml
- TMDb API key (free) - [Get yours here](https://www.themoviedb.org/settings/api)

See [TMDB_SETUP.md](TMDB_SETUP.md) for detailed API setup instructions.

For comprehensive usage examples including automation scripts and advanced filtering, see [USAGE_EXAMPLES.md](USAGE_EXAMPLES.md).

## Roadmap

- [x] Single poster download
- [x] **Batch processing for recent additions**
- [x] **Multi-page archive processing** (`--latest --pages=10`)
- [x] **Download all posters for a specific year**
- [x] **Command-line interface** (`--latest`, `--year`, `--genre`, `--pages`)
- [x] Genre blocklist filtering
- [x] Genre filter with AND logic
- [x] **Auto-discovery of all posters for a specific movie** (`--movie`)
- [x] **Unified configuration system** (single `config.yaml` file)
- [x] **Automation schedule control** (enable/disable, per-day control)
- [ ] Prototype browsable poster gallery web UI

## License

MIT License - See LICENSE file for details
