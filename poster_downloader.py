#!/usr/bin/env python3
"""
IMP Awards Poster Scraper
Downloads the highest resolution movie poster from a given poster page URL.
Priority: XXXLG > XXLG > XLG > LG (configurable)

Version: 1.4.0
Repository: https://github.com/darthrootbeer/imp-awards-scraper
"""

__version__ = "1.4.0"

import os
import re
import sys
import json
import yaml
import argparse
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin
from dotenv import load_dotenv

from digest_tracker import DigestTracker
from genre_fallback import classify_posters, mdblist_genres
from email_sender import EmailSender
from schedule_checker import should_run_today

# Load environment variables from .env file
load_dotenv()

# Unified configuration file
CONFIG_FILE = 'config.yaml'

def load_config():
    """Load unified configuration from config.yaml"""
    default_config = {
        'files': {
            'movie_metadata': 'movie_metadata.json',
            'email_tracking': 'email_tracking.json',
            'digest_state': 'digest_state.json',
            'downloads_dir': 'downloads'
        },
        'tmdb': {
            'base_url': 'https://api.themoviedb.org/3'
        },
        'genres': {},
        'resolutions': {
            'XXXLG': {'allow': True},
            'XXLG': {'allow': True},
            'XLG': {'allow': True},
            'LG': {'allow': False}
        },
        'http': {
            'timeout_seconds': 30,
            'user_agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        },
        'site': {
            'base_url': 'http://www.impawards.com',
            'latest_url': 'http://www.impawards.com/archives/latest.html'
        }
    }
    
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                user_config = yaml.safe_load(f) or {}
                # Merge with defaults
                for key, value in user_config.items():
                    if isinstance(value, dict) and key in default_config:
                        default_config[key].update(value)
                    else:
                        default_config[key] = value
        except Exception as e:
            print(f"  Warning: Could not load {CONFIG_FILE}: {e}")
            print(f"  Using default configuration")
    
    return default_config

# Load configuration
CONFIG = load_config()

# TMDb API Configuration
# Get your free API key at: https://www.themoviedb.org/settings/api
TMDB_API_KEY = os.environ.get('TMDB_API_KEY', '')  # Loaded from .env file or environment variable
TMDB_BASE_URL = CONFIG['tmdb']['base_url']

# File paths from config
MOVIE_METADATA_FILE = CONFIG['files']['movie_metadata']


class MovieMetadataStore:
    """Handles persistent storage of movie-level metadata."""

    def __init__(self, path: str = MOVIE_METADATA_FILE):
        self.path = path
        self.data: Dict[str, Dict] = self._load()

    def _load(self) -> Dict[str, Dict]:
        if os.path.exists(self.path):
            try:
                with open(self.path, 'r', encoding='utf-8') as fh:
                    return json.load(fh)
            except Exception as exc:
                print(f"  Warning: Could not load {self.path}: {exc}")
        return {}

    def save(self) -> None:
        tmp_path = f"{self.path}.tmp"
        with open(tmp_path, 'w', encoding='utf-8') as fh:
            json.dump(self.data, fh, indent=2)
        os.replace(tmp_path, self.path)

    def update_movie(self, movie_id: str, metadata: Dict, poster_info: Optional[Dict] = None, source_url: Optional[str] = None) -> None:
        movie_id = str(movie_id)
        entry = self.data.get(movie_id, {
            'movie_id': movie_id,
            'movie_title': metadata.get('movie_title'),
            'movie_slug': metadata.get('movie_slug'),
            'year': metadata.get('year'),
            'release_date': metadata.get('release_date'),
            'genres': [],
            'imdb_id': metadata.get('imdb_id'),
            'tmdb_id': metadata.get('tmdb_id'),
            'posters': [],
            'source_urls': [],
            'last_updated': None
        })

        # Update scalar fields if new information is available
        for field in ['movie_title', 'movie_slug', 'year', 'release_date', 'imdb_id', 'tmdb_id']:
            value = metadata.get(field)
            if value and not entry.get(field):
                entry[field] = value

        # Merge genres
        genres = metadata.get('genres') or []
        if genres:
            existing_genres = set(entry.get('genres', []))
            existing_genres.update(genres)
            entry['genres'] = sorted(existing_genres)

        # Merge source URLs
        if source_url:
            urls = set(entry.get('source_urls', []))
            urls.add(source_url)
            entry['source_urls'] = sorted(urls)

        # Merge poster info
        if poster_info:
            posters = entry.get('posters', [])
            existing_paths = {p.get('local_path') for p in posters if p.get('local_path')}
            if poster_info.get('local_path') not in existing_paths:
                posters.append(poster_info)
            entry['posters'] = posters

        entry['last_updated'] = datetime.now(timezone.utc).isoformat()
        self.data[movie_id] = entry
        self.save()


class PosterDownloader:
    def __init__(self, base_url=None):
        # Use config value or fallback
        self.base_url = base_url or CONFIG['site']['base_url']
        self.session = requests.Session()
        
        # HTTP settings from config
        user_agent = CONFIG['http'].get('user_agent', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
        self.session.headers.update({
            'User-Agent': user_agent,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'DNT': '1',
            'Connection': 'keep-alive'
        })
        self.timeout = CONFIG['http'].get('timeout_seconds', 30)
        
        # Load genre and resolution configs from unified config
        self.genre_config = CONFIG.get('genres', {})
        self.resolution_config = CONFIG.get('resolutions', {})
        
        # Show which resolutions are enabled
        enabled = [name for name, settings in self.resolution_config.items() 
                  if isinstance(settings, dict) and settings.get('allow', True)]
        if enabled:
            print(f"  Resolution settings: {', '.join(enabled)} enabled")
        
        self.metadata_store = MovieMetadataStore()
        self.last_skip_reason = None
        self.last_poster_info = None
    
    def check_genre_blocklist(self, genres):
        """
        Check if any of the movie's genres are blocked.
        
        Args:
            genres: List of genre strings
            
        Returns:
            tuple: (is_blocked: bool, blocked_genres: list)
        """
        if not self.genre_config:
            return False, []
        
        blocked = []
        for genre in genres:
            genre_setting = self.genre_config.get(genre, {})
            if isinstance(genre_setting, dict):
                if not genre_setting.get('allow', True):
                    blocked.append(genre)
        
        return len(blocked) > 0, blocked
    
    def check_genre_filter(self, movie_genres, required_genres):
        """
        Check if movie matches required genre filter (AND logic).
        
        Args:
            movie_genres: List of genre strings from the movie
            required_genres: List of required genre strings (all must match)
            
        Returns:
            tuple: (matches: bool, missing_genres: list)
        """
        if not required_genres:
            return True, []
        
        # Convert to case-insensitive comparison
        movie_genres_lower = [g.lower() for g in movie_genres]
        
        missing = []
        for required in required_genres:
            required_lower = required.lower()
            if required_lower not in movie_genres_lower:
                missing.append(required)
        
        return len(missing) == 0, missing
    
    def get_older_page_link(self, soup):
        """
        Extract the "older" page link from a latest/archive page.
        
        Args:
            soup: BeautifulSoup object of the page
            
        Returns:
            str: Relative URL to older page (e.g., 'page1637.html') or None
        """
        # Look for link with "older" text
        for link in soup.find_all('a', href=True):
            if 'older' in link.get_text().lower():
                href = link['href']
                # Should be format: page1637.html or " page1637.html"
                href = href.strip()
                if 'page' in href and '.html' in href:
                    return href
        return None
    
    def get_recent_posters(
        self,
        latest_url: str = None,
        num_pages: int = 1,
        stop_after_ids: Optional[set] = None,
        return_details: bool = False
    ):
        if latest_url is None:
            latest_url = CONFIG['site']['latest_url']
        """
        Fetch all poster URLs from the latest additions page(s).
        
        Args:
            latest_url: URL to the latest additions page
            num_pages: Number of recent pages to process (default: 1)
            stop_after_ids: Optional set of poster URLs that indicates when to stop crawling
            return_details: When True, return (poster_urls, metadata dict)
            
        Returns:
            list: List of full poster page URLs from all requested pages
        """
        all_poster_links = []
        current_url = latest_url
        seen_links = set()
        stop_ids = set(stop_after_ids or [])
        found_known = False
        known_skipped = 0
        pages_fetched = 0
        
        for page_num in range(1, num_pages + 1):
            print(f"\nFetching recent additions page {page_num}/{num_pages}: {current_url}")
            
            try:
                response = self.session.get(current_url, timeout=self.timeout)
                response.raise_for_status()
                soup = BeautifulSoup(response.content, 'lxml')
                
                # Find all links that match poster pattern: ../YEAR/poster_name.html
                poster_links: List[str] = []
                
                # Look for links in thumbnail divs (class="minimal_thumb")
                for div in soup.find_all('div', class_='minimal_thumb'):
                    link = div.find('a', href=True)
                    if link:
                        href = link['href']
                        # Pattern: ../2025/movie_name.html
                        if href.startswith('../') and '.html' in href:
                            # Convert relative URL to full URL
                            # ../2025/tron_ares.html -> http://www.impawards.com/2025/tron_ares.html
                            clean_href = href.replace('../', '')
                            full_url = f"{self.base_url}/{clean_href}"
                            if full_url in seen_links:
                                continue
                            seen_links.add(full_url)
                            # Skip posters already handled, but keep reading.
                            # The site re-lists older posters near the top,
                            # so stopping at the first known poster used to
                            # drop every new poster listed below it.
                            if stop_ids and full_url in stop_ids:
                                found_known = True
                                known_skipped += 1
                                continue
                            poster_links.append(full_url)
                
                print(f"  ✓ Found {len(poster_links)} new posters on this page")
                all_poster_links.extend(poster_links)
                pages_fetched += 1
                
                # If we need more pages, find the "older" link
                if page_num < num_pages:
                    older_link = self.get_older_page_link(soup)
                    if older_link:
                        # Construct next URL
                        current_url = f"http://www.impawards.com/archives/{older_link}"
                    else:
                        print(f"  Warning: Could not find 'older' link. Stopping at page {page_num}")
                        break
                
            except Exception as e:
                print(f"  ✗ Error fetching page {page_num}: {e}")
                break
        
        print(
            f"\n✓ Total: {len(all_poster_links)} new posters across {pages_fetched} page(s)"
            f" ({known_skipped} already handled)"
        )
        if pages_fetched and not found_known and stop_ids:
            print("  ⚠️  No already-handled posters in the window. Posters older than the")
            print("     window may have been missed; raise --digest-pages for one run.")
        
        details = {
            'pages_fetched': pages_fetched,
            'found_known': found_known,
            'known_skipped': known_skipped,
            'stop_reason': 'max_pages'
        }
        
        if return_details:
            return all_poster_links, details
        return all_poster_links
    
    def get_year_posters(self, year):
        """
        Fetch all poster URLs for a specific year.
        
        Args:
            year: Year to fetch posters for (e.g., 2024)
            
        Returns:
            list: List of full poster page URLs
        """
        # Use the "std.html" page which shows all posters on one page
        year_url = f"{self.base_url}/{year}/std.html"
        print(f"\nFetching all posters for {year} from: {year_url}")
        
        try:
            response = self.session.get(year_url, timeout=self.timeout)
            response.raise_for_status()
            soup = BeautifulSoup(response.content, 'lxml')
            
            # Find all links in the page
            poster_links = []
            
            for link in soup.find_all('a', href=True):
                href = link['href']
                # Look for poster links: movie_name.html, movie_name_ver2.html, etc.
                # Exclude navigation links (alpha1.html, alpha2.html, std.html, etc.)
                if (href.endswith('.html') and 
                    not href.startswith('/') and 
                    not href.startswith('http') and
                    not href.startswith('#') and
                    'alpha' not in href and
                    'std' not in href):
                    
                    full_url = f"{self.base_url}/{year}/{href}"
                    poster_links.append(full_url)
            
            # Remove duplicates (each poster appears twice in the HTML)
            poster_links = list(dict.fromkeys(poster_links))
            
            print(f"✓ Found {len(poster_links)} posters for year {year}")
            
            return poster_links
            
        except Exception as e:
            print(f"✗ Error fetching posters for year {year}: {e}")
            return []
    
    def get_movie_posters(self, movie_identifier, return_details=False):
        """
        Fetch all poster URLs for a specific movie (all variants).
        
        Args:
            movie_identifier: Path or full URL to a movie poster page
            return_details: Whether to return (posters, metadata) tuple
            
        Returns:
            list: List of full poster page URLs (and optional metadata dict)
        """
        if movie_identifier.startswith('http'):
            movie_url = movie_identifier
        else:
            movie_identifier = movie_identifier.lstrip('/')
            movie_url = f"{self.base_url}/{movie_identifier}"
        
        print(f"\nFetching movie posters from: {movie_url}")
        
        try:
            response = self.session.get(movie_url, timeout=self.timeout)
            response.raise_for_status()
            soup = BeautifulSoup(response.content, 'lxml')
            
            match = re.search(r'/(\d{4})/([^/]+)\.html$', movie_url)
            year = match.group(1) if match else "unknown"
            base_name = match.group(2) if match else os.path.splitext(os.path.basename(movie_url))[0]
            
            title_tag = soup.find('title')
            movie_title = None
            if title_tag:
                title_text = title_tag.text
                title_match = re.search(r'(.+?) Movie Poster', title_text)
                if title_match:
                    movie_title = title_match.group(1).strip()
            
            poster_links = []
            seen = set()
            
            def add_link(candidate_url):
                if candidate_url not in seen:
                    seen.add(candidate_url)
                    poster_links.append(candidate_url)
            
            add_link(movie_url)
            
            for link in soup.find_all('a', href=True):
                href = link['href']
                candidate = urljoin(movie_url, href)
                filename = os.path.basename(candidate).lower()
                
                if not filename.endswith('.html'):
                    continue
                
                if not re.match(rf"{re.escape(base_name.lower())}(_ver\d+)?\.html$", filename):
                    continue
                
                add_link(candidate)
            
            print(f"✓ Found {len(poster_links)} poster page(s) for {base_name}")
            
            details = {
                'movie_title': movie_title or base_name.replace('_', ' ').title(),
                'base_name': base_name,
                'year': year
            }
            
            return (poster_links, details) if return_details else poster_links
        
        except Exception as e:
            print(f"✗ Error fetching posters for movie {movie_identifier}: {e}")
            return ([], {}) if return_details else []

    def parse_poster_page(self, url):
        """
        Parse a poster page and extract available resolution information.
        
        Returns:
            dict: {
                'movie_name': str,
                'year': str,
                'poster_number': str,
                'xxlg': {'link': str, 'dimensions': str} or None,
                'xlg': {'link': str, 'dimensions': str} or None,
                'base_name': str
            }
        """
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.content, 'lxml')
        
        # Extract movie title and year from page title
        # Format: "Tron: Ares Movie Poster (#1 of 31) - IMP Awards"
        title_tag = soup.find('title')
        if title_tag:
            title_text = title_tag.text
            # Extract movie name and poster number
            match = re.search(r'(.+?) Movie Poster \(#(\d+) of (\d+)\)', title_text)
            if match:
                movie_name = match.group(1).strip()
                poster_number = match.group(2)
                poster_total = match.group(3)
            else:
                # Movies with only one poster have no "(#1 of N)" part
                single = re.search(r'(.+?) Movie Poster', title_text)
                movie_name = single.group(1).strip() if single else "Unknown"
                poster_number = "1"
                poster_total = "1" if single else None
        else:
            movie_name = "Unknown"
            poster_number = "1"
            poster_total = None
        
        # Extract year from breadcrumb or URL
        year_match = re.search(r'/(\d{4})/', url)
        year = year_match.group(1) if year_match else "unknown"
        
        # Extract base name from URL
        # Format: http://www.impawards.com/2025/tron_ares.html
        url_match = re.search(r'/(\d{4})/([^/]+)\.html$', url)
        base_name = url_match.group(2) if url_match else None
        
        # Find "other sizes:" section
        # Looking for: other sizes: <a href = tron_ares_xlg.html>1013x1500</a> / <a href = tron_ares_xxlg.html>2025x3000</a>
        page_text = soup.get_text()
        
        result = {
            'movie_name': movie_name,
            'year': year,
            'poster_number': poster_number,
            'poster_total': poster_total,
            'base_name': base_name,
            'movie_slug': None,
            'xxxlg': None,
            'xxlg': None,
            'xlg': None,
            'lg': None
        }

        if base_name:
            result['movie_slug'] = re.sub(r'_ver\d+$', '', base_name)
        
        # Find all links in the "other sizes:" section
        # Look for the paragraph containing "other sizes:"
        for p in soup.find_all('p', class_='small'):
            if 'other sizes:' in p.get_text():
                # Find all links within this section
                for link in p.find_all('a'):
                    href = link.get('href', '')
                    dimensions = link.get_text().strip()
                    
                    # Only process links that have dimension text (e.g., "1080x1350")
                    # This filters out the second <a> tag that wraps the image
                    if not dimensions or 'x' not in dimensions:
                        continue
                    
                    # Check for all possible resolution sizes
                    if '_xxxlg.html' in href:
                        result['xxxlg'] = {
                            'link': href,
                            'dimensions': dimensions
                        }
                    elif '_xxlg.html' in href:
                        result['xxlg'] = {
                            'link': href,
                            'dimensions': dimensions
                        }
                    elif '_xlg.html' in href:
                        result['xlg'] = {
                            'link': href,
                            'dimensions': dimensions
                        }
                    elif '_lg.html' in href:
                        result['lg'] = {
                            'link': href,
                            'dimensions': dimensions
                        }
        
        # The standard image shown on the page itself. Some older posters
        # have no other sizes at all, so this is the last-resort fallback.
        if base_name and soup.find('img', src=f'posters/{base_name}.jpg'):
            result['standard'] = {
                'link': f'{base_name}.html',
                'dimensions': 'standard size'
            }
        
        return result

    def extract_imdb_url(self, soup):
        """
        Extract IMDb URL from the poster page.
        
        Args:
            soup: BeautifulSoup object of the poster page
            
        Returns:
            str: IMDb URL or None if not found
        """
        # Look for IMDb link: <a href = http://www.imdb.com/title/tt6604188 target = _blank>IMDb</a>
        for link in soup.find_all('a'):
            href = link.get('href', '')
            if 'imdb.com/title/' in href:
                # Ensure it uses https
                if href.startswith('http://'):
                    href = href.replace('http://', 'https://')
                elif not href.startswith('https://'):
                    href = 'https://' + href
                return href
        return None

    def fetch_tmdb_metadata(self, imdb_id):
        """
        Fetch movie metadata from TMDb using an IMDb ID.
        
        Args:
            imdb_id: IMDb ID (e.g., 'tt6604188')
        
        Returns:
            dict: Metadata containing genres, release_date, tmdb_id, title.
        """
        metadata = {
            'imdb_id': imdb_id,
            'tmdb_id': None,
            'title': None,
            'release_date': None,
            'genres': []
        }
        
        if not TMDB_API_KEY:
            print("  Warning: TMDb API key not set. Set TMDB_API_KEY environment variable.")
            print("  Get your free API key at: https://www.themoviedb.org/settings/api")
            return metadata
        
        try:
            # Use TMDb /find endpoint to search by IMDb ID
            url = f"{TMDB_BASE_URL}/find/{imdb_id}"
            params = {
                'api_key': TMDB_API_KEY,
                'external_source': 'imdb_id'
            }
            
            print(f"  Fetching metadata from TMDb...")
            timeout = CONFIG['http'].get('timeout_seconds', 30)
            response = requests.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            
            data = response.json()
            movie_results = data.get('movie_results', [])
            if movie_results:
                movie = movie_results[0]
                metadata['tmdb_id'] = movie.get('id')
                metadata['title'] = movie.get('title') or movie.get('original_title')
                metadata['release_date'] = movie.get('release_date')
                genre_ids = movie.get('genre_ids', [])
                metadata['genres'] = self.get_genre_names_from_ids(genre_ids)
            
            # Fetch full movie details to enrich metadata if TMDb ID is available
            if metadata['tmdb_id']:
                detail_url = f"{TMDB_BASE_URL}/movie/{metadata['tmdb_id']}"
                detail_params = {'api_key': TMDB_API_KEY}
                timeout = CONFIG['http'].get('timeout_seconds', 30)
                detail_resp = requests.get(detail_url, params=detail_params, timeout=timeout)
                detail_resp.raise_for_status()
                detail_data = detail_resp.json()
                metadata['release_date'] = detail_data.get('release_date') or metadata['release_date']
                detail_genres = detail_data.get('genres')
                if detail_genres:
                    metadata['genres'] = [g.get('name', '').strip() for g in detail_genres if g.get('name')]
                if not metadata['title']:
                    metadata['title'] = detail_data.get('title') or detail_data.get('original_title')
            
            return metadata
        except Exception as e:
            print(f"  Warning: Could not fetch TMDb data: {e}")
            return metadata
    
    def get_genre_names_from_ids(self, genre_ids):
        """
        Convert TMDb genre IDs to genre names.
        
        Args:
            genre_ids: List of genre IDs
            
        Returns:
            list: List of genre names
        """
        # TMDb genre mappings (as of 2024)
        genre_map = {
            28: 'Action', 12: 'Adventure', 16: 'Animation', 35: 'Comedy',
            80: 'Crime', 99: 'Documentary', 18: 'Drama', 10751: 'Family',
            14: 'Fantasy', 36: 'History', 27: 'Horror', 10402: 'Music',
            9648: 'Mystery', 10749: 'Romance', 878: 'Science Fiction',
            10770: 'TV Movie', 53: 'Thriller', 10752: 'War', 37: 'Western'
        }
        
        return [genre_map.get(gid, f'Unknown ({gid})') for gid in genre_ids]

    def construct_image_url(self, resolution_link, year):
        """
        Construct the image URL from the resolution HTML link.
        
        Args:
            resolution_link: Link to resolution page (e.g., 'tron_ares_xxlg.html')
            year: Year folder (e.g., '2025')
            
        Returns:
            str: Full URL to the actual image file
        """
        # Extract base name and suffix from link
        # e.g., 'tron_ares_xxlg.html' -> 'tron_ares_xxlg'
        base_with_suffix = resolution_link.replace('.html', '')
        
        # Construct image URL: http://www.impawards.com/{year}/posters/{base_with_suffix}.jpg
        image_url = f"{self.base_url}/{year}/posters/{base_with_suffix}.jpg"
        
        return image_url

    def check_file_exists(self, file_path):
        """
        Check if a file already exists and is valid.
        
        Args:
            file_path: Path to check
            
        Returns:
            bool: True if file exists and has content, False otherwise
        """
        if os.path.exists(file_path):
            file_size = os.path.getsize(file_path)
            if file_size > 0:
                return True
        return False
    
    def download_image(self, url, save_path, skip_if_exists=True):
        """
        Download an image from URL to save_path.
        
        Args:
            url: Image URL
            save_path: Local file path to save to
            skip_if_exists: Skip download if file already exists (default: True)
            
        Returns:
            tuple: (success: bool, already_existed: bool)
        """
        # Check if file already exists
        if skip_if_exists and self.check_file_exists(save_path):
            file_size = os.path.getsize(save_path)
            print(f"✓ Already downloaded: {save_path} ({file_size:,} bytes)")
            return True, True
        
        print(f"Downloading: {url}")
        response = self.session.get(url, stream=True, timeout=self.timeout)
        response.raise_for_status()
        
        # Create directory if it doesn't exist
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        
        # Download and save
        with open(save_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
        
        file_size = os.path.getsize(save_path)
        print(f"✓ Saved to: {save_path} ({file_size:,} bytes)")
        return True, False

    @staticmethod
    def release_year(release_date, url):
        """Year the movie came out: TMDb's date first, else the site's year folder."""
        if release_date and re.match(r'\d{4}', release_date):
            return int(release_date[:4])
        match = re.search(r'impawards\.com/(\d{4})/', url or '')
        return int(match.group(1)) if match else None

    def process_poster_page(self, url, output_dir="downloads", prompt_confirm=True, required_genres=None, skip_existing=True, allow_small_fallback=False, min_release_year=None):
        """
        Process a single poster page: parse, identify best resolution, and download.
        
        Args:
            url: Poster page URL
            output_dir: Base directory for downloads
            prompt_confirm: Whether to ask for confirmation before downloading (default: True)
            required_genres: List of required genres (AND logic) or None to skip filter
            skip_existing: Whether to skip already downloaded files (default: True)
            allow_small_fallback: Use the LG size even if disabled in config,
                when nothing larger exists (used on a poster's last retry)
            min_release_year: Skip movies released before this year (used by
                the digest to drop reissue posters for older films)
        
        Returns:
            tuple: (success: bool, already_existed: bool, save_path: Optional[str])
        
        After the call, self.last_skip_reason says why a poster was skipped
        ('blocked', 'old_release', 'no_large_size', 'cancelled', 'download_failed')
        or is None,
        and self.last_poster_info holds title and details for the email.
        """
        self.last_skip_reason = None
        self.last_poster_info = None
        # Parse the page
        print(f"\nFetching poster page: {url}")
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'lxml')
        
        # Extract IMDb URL and gather metadata
        imdb_url = self.extract_imdb_url(soup)
        genres: List[str] = []
        genre_source: Optional[str] = None
        tmdb_metadata: Dict[str, Optional[str]] = {}
        imdb_id: Optional[str] = None
        
        if imdb_url:
            print(f"✓ Found IMDb URL: {imdb_url}")
            imdb_id_match = re.search(r'title/(tt\d+)', imdb_url)
            if imdb_id_match:
                imdb_id = imdb_id_match.group(1)
                tmdb_metadata = self.fetch_tmdb_metadata(imdb_id)
                genres = tmdb_metadata.get('genres', []) or []
                genre_source = 'tmdb' if genres else None
                if not genres:
                    # TMDb often lacks brand-new movies; try MDBList next.
                    genres = mdblist_genres(imdb_id)
                    genre_source = 'mdblist' if genres else None
                if genres:
                    print(f"✓ Genres ({genre_source}): {', '.join(genres)}")
                else:
                    print("  No genre information found (TMDb and MDBList)")
            else:
                print("  Could not extract IMDb ID from URL")
        else:
            print("✗ No IMDb URL found on poster page")
        
        if genres:
            if required_genres:
                matches, missing = self.check_genre_filter(genres, required_genres)
                if not matches:
                    print(f"✗ FILTERED: Movie missing required genre(s): {', '.join(missing)}")
                    print(f"  Required: {', '.join(required_genres)}")
                    self.last_skip_reason = 'blocked'
                    return False, False, None
            
            is_blocked, blocked_genres = self.check_genre_blocklist(genres)
            if is_blocked:
                print(f"✗ BLOCKED: Movie contains blocked genre(s): {', '.join(blocked_genres)}")
                print(f"  Edit {CONFIG_FILE} to change genre settings")
                self.last_skip_reason = 'blocked'
                return False, False, None
        
        if min_release_year:
            release_year = self.release_year(tmdb_metadata.get('release_date'), url)
            if release_year and release_year < min_release_year:
                print(f"✗ OLD RELEASE: Movie came out in {release_year}, before {min_release_year} - SKIPPING")
                self.last_skip_reason = 'old_release'
                return False, False, None
        
        # Parse poster info
        info = self.parse_poster_page(url)
        
        print(f"\nMovie: {info['movie_name']}")
        print(f"Year: {info['year']}")
        print(f"Poster: #{info['poster_number']}")
        
        # Determine which resolution to download based on configuration
        selected_size = None
        selected_info = None
        
        resolution_priority = [
            ('xxxlg', 'XXXLG'),
            ('xxlg', 'XXLG'),
            ('xlg', 'XLG'),
            ('lg', 'LG')
        ]
        
        for res_key, res_name in resolution_priority:
            if info.get(res_key):
                res_config = self.resolution_config.get(res_name, {})
                is_allowed = res_config.get('allow', True) if isinstance(res_config, dict) else True
                
                if is_allowed:
                    selected_size = res_key
                    selected_info = info[res_key]
                    print(f"✓ {res_name} available: {selected_info['dimensions']}")
                    break
                else:
                    print(f"  {res_name} available but disabled in {CONFIG_FILE}")
        
        if (not selected_size or not selected_info) and allow_small_fallback:
            for fallback_key in ('lg', 'standard'):
                if info.get(fallback_key):
                    selected_size = fallback_key
                    selected_info = info[fallback_key]
                    print(f"✓ Last retry: sending the smaller {fallback_key} image: {selected_info['dimensions']}")
                    break
        
        if not selected_size or not selected_info:
            print(f"✗ No enabled resolutions found - SKIPPING")
            print(f"  Edit {CONFIG_FILE} to enable resolutions")
            self.last_skip_reason = 'no_large_size'
            return False, False, None
        
        if prompt_confirm:
            print()
            response = input("Proceed with download? (yes/no): ").strip().lower()
            if response not in ['yes', 'y']:
                print("Download cancelled by user")
                self.last_skip_reason = 'cancelled'
                return False, False, None
        
        download_url = self.construct_image_url(
            selected_info['link'],
            info['year']
        )
        
        base_filename = info.get('base_name') or 'poster'
        dims_token = selected_info['dimensions'].replace(' ', '-')
        filename = f"{info['year']}_{base_filename}_{selected_size.upper()}_{dims_token}.jpg"
        save_path = os.path.join(output_dir, filename)
        
        success, already_existed = self.download_image(download_url, save_path, skip_if_exists=skip_existing)
        if success or already_existed:
            movie_slug = info.get('movie_slug') or info.get('base_name')
            movie_key = (
                (tmdb_metadata.get('tmdb_id') if tmdb_metadata else None)
                or imdb_id
                or (f"{info['year']}_{movie_slug}" if movie_slug else None)
                or url
            )
            movie_metadata_payload = {
                'movie_title': (tmdb_metadata.get('title') if tmdb_metadata else None) or info['movie_name'],
                'movie_slug': movie_slug,
                'year': info.get('year'),
                'release_date': tmdb_metadata.get('release_date') if tmdb_metadata else None,
                'genres': genres,
                'imdb_id': imdb_id,
                'tmdb_id': tmdb_metadata.get('tmdb_id') if tmdb_metadata else None
            }
            poster_metadata_payload = {
                'poster_page': url,
                'local_path': os.path.relpath(save_path),
                'poster_number': info.get('poster_number'),
                'resolution': selected_size.upper(),
                'dimensions': selected_info.get('dimensions'),
                'variant_slug': info.get('base_name'),
                'downloaded_at': datetime.now(timezone.utc).isoformat()
            }
            self.metadata_store.update_movie(
                movie_key,
                movie_metadata_payload,
                poster_info=poster_metadata_payload,
                source_url=url
            )
            self.last_poster_info = {
                'title': movie_metadata_payload['movie_title'],
                'year': info.get('year'),
                'release_date': movie_metadata_payload['release_date'],
                'genres': genres,
                'genre_source': genre_source,
                'poster_number': info.get('poster_number'),
                'poster_total': info.get('poster_total'),
                'resolution': selected_size.upper(),
                'dimensions': selected_info.get('dimensions'),
                'page_url': url,
                'image_url': download_url,
                'movie_key': str(movie_key),
                'small_only': selected_size in ('lg', 'standard'),
            }
            return success, already_existed, save_path
        self.last_skip_reason = 'download_failed'
        return success, already_existed, None


def main():
    # Parse command-line arguments
    parser = argparse.ArgumentParser(
        description='IMP Awards Poster Downloader - Download high-resolution movie posters',
        epilog='If no arguments provided, interactive menu will be shown.'
    )
    parser.add_argument('--latest', action='store_true',
                        help='Download all posters from the recent additions page')
    parser.add_argument('--year', type=int, metavar='YEAR',
                        help='Download all posters for a specific year (e.g., --year=2024)')
    parser.add_argument('--genre', action='append', metavar='GENRE',
                        help='Filter by genre (can be used multiple times for AND logic, e.g., --genre=animation --genre=comedy)')
    parser.add_argument('--pages', type=int, metavar='N',
                        help='Number of recent pages to process (use with --latest, e.g., --latest --pages=5)')
    parser.add_argument('--startfresh', action='store_true',
                        help='Clear downloads folder and start fresh')
    parser.add_argument('--movie', metavar='MOVIE',
                        help='Download all posters for a specific movie (enter path or full URL, e.g., 2025/tron_ares.html)')
    parser.add_argument('--email-digest', action='store_true',
                        help='Send email digest of new posters since the last successful digest run')
    parser.add_argument('--digest-pages', type=int, metavar='N', default=5,
                        help='Maximum number of latest pages to scan when building the digest (default: 5)')
    parser.add_argument('--digest-test', action='store_true',
                        help='Prefix digest email subjects with [TEST]')
    
    args = parser.parse_args()
    
    print("=" * 60)
    print("IMP Awards Poster Downloader")
    print("=" * 60)
    print()
    
    # Handle --startfresh flag
    skip_existing = not args.startfresh  # Disable duplicate checking if starting fresh
    
    if args.startfresh:
        import shutil
        downloads_dir = 'downloads'
        if os.path.exists(downloads_dir):
            print(f"🗑️  Clearing downloads folder...")
            shutil.rmtree(downloads_dir)
            print(f"✓ Downloads folder cleared\n")
        else:
            print(f"ℹ️  Downloads folder doesn't exist yet\n")
    
    downloader = PosterDownloader()
    
    # Check for command-line mode
    if args.email_digest:
        max_pages = args.digest_pages if args.digest_pages and args.digest_pages > 0 else 5
        subject_prefix = "[TEST]" if args.digest_test else ""
        run_email_digest(
            downloader,
            max_pages=max_pages,
            required_genres=args.genre,
            subject_prefix=subject_prefix,
            skip_existing=skip_existing
        )
        return
    if args.movie:
        process_movie_posters(
            downloader,
            args.movie,
            required_genres=args.genre,
            auto_confirm=True,
            skip_existing=skip_existing
        )
        return
    if args.latest:
        # Process recent additions via command line (auto-confirm for automation)
        num_pages = args.pages if args.pages else 1
        process_recent_additions(downloader, required_genres=args.genre, num_pages=num_pages, auto_confirm=True, skip_existing=skip_existing)
        return
    elif args.year:
        # Process specific year via command line (auto-confirm for automation)
        process_year_posters(downloader, args.year, required_genres=args.genre, auto_confirm=True, skip_existing=skip_existing)
        return
    
    # Interactive menu mode
    print("What would you like to do?")
    print()
    print("1. Process recent additions (latest.html)")
    print("2. Download single poster (enter URL)")
    print("3. Download all posters for a specific year")
    print("4. Download all posters for a specific movie")
    print()
    
    choice = input("Enter choice (1-4): ").strip()
    print()
    
    if choice == '1':
        # Process recent additions
        process_recent_additions(downloader)
    elif choice == '2':
        # Single poster download
        url = input("Enter poster page URL: ").strip()
        
        if not url:
            print("✗ No URL provided")
            sys.exit(1)
        
        if not url.startswith('http'):
            print("✗ URL must start with http:// or https://")
            sys.exit(1)
        
        print()
        try:
            success, already_existed, _ = downloader.process_poster_page(url)
            if success:
                if already_existed:
                    print("\n✓ Already downloaded!")
                else:
                    print("\n✓ Download complete!")
            else:
                sys.exit(1)
        except Exception as e:
            print(f"\n✗ Error: {e}")
            import traceback
            traceback.print_exc()
            sys.exit(1)
    elif choice == '3':
        year = input("Enter year (e.g., 2024): ").strip()
        try:
            year_int = int(year)
            process_year_posters(downloader, year_int)
        except ValueError:
            print("✗ Invalid year")
            sys.exit(1)
    elif choice == '4':
        movie_input = input("Enter movie poster page path or URL (e.g., 2025/tron_ares.html): ").strip()
        if not movie_input:
            print("✗ No movie specified")
            sys.exit(1)
        process_movie_posters(downloader, movie_input)
    else:
        print("✗ Invalid choice")
        sys.exit(1)


def process_recent_additions(downloader, required_genres=None, num_pages=1, auto_confirm=False, skip_existing=True):
    """
    Process all posters from the recent additions page(s).
    
    Args:
        downloader: PosterDownloader instance
        required_genres: List of required genres (AND logic) or None
        num_pages: Number of recent pages to process (default: 1)
        auto_confirm: If True, skip confirmation prompt (for command-line mode)
        skip_existing: Whether to skip already downloaded files (default: True)
    """
    # Get list of recent posters
    poster_urls = downloader.get_recent_posters(num_pages=num_pages)
    
    if not poster_urls:
        print("✗ No posters found on recent additions page")
        return
    
    print(f"\nReady to process {len(poster_urls)} posters from recent additions")
    if required_genres:
        print(f"Genre filter: Movies must match ALL of: {', '.join(required_genres)}")
    print("Posters will be filtered by your genre blocklist settings")
    print()
    
    if not auto_confirm:
        response = input(f"Continue with batch processing? (yes/no): ").strip().lower()
        if response not in ['yes', 'y']:
            print("Cancelled by user")
            return
    
    print("\n" + "=" * 60)
    print("Starting batch processing...")
    print("=" * 60)
    
    stats = {
        'total': len(poster_urls),
        'downloaded': 0,
        'already_downloaded': 0,
        'skipped': 0,
        'blocked': 0,
        'errors': 0
    }
    
    for i, url in enumerate(poster_urls, 1):
        print(f"\n[{i}/{stats['total']}] Processing: {url}")
        print("-" * 60)
        
        try:
            success, already_existed, _ = downloader.process_poster_page(
                url,
                prompt_confirm=False,
                required_genres=required_genres,
                skip_existing=skip_existing
            )
            if success:
                stats['downloaded'] += 1
            elif already_existed:
                stats['already_downloaded'] += 1
            else:
                stats['skipped'] += 1
        except KeyboardInterrupt:
            print("\n\n✗ Interrupted by user")
            break
        except Exception as e:
            print(f"✗ Error processing poster: {e}")
            stats['errors'] += 1
            continue
    
    # Final statistics
    print("\n" + "=" * 60)
    print("BATCH PROCESSING COMPLETE")
    print("=" * 60)
    print(f"Total posters:        {stats['total']}")
    print(f"New downloads:        {stats['downloaded']}")
    print(f"Already downloaded:   {stats['already_downloaded']}")
    print(f"Skipped:              {stats['skipped']}")
    print(f"Errors:               {stats['errors']}")
    print("=" * 60)


def run_email_digest(
    downloader,
    max_pages: int,
    required_genres=None,
    subject_prefix: str = "",
    skip_existing: bool = True
):
    """
    Crawl recent additions, retry posters that were waiting, download new
    files, and send the email digest.
    """
    # Check schedule configuration
    should_run, reason = should_run_today()
    if not should_run:
        print(f"ℹ️  Skipping digest run: {reason}")
        return
    
    tracker = DigestTracker()
    known_ids = tracker.get_known_ids()
    retry_days = int(CONFIG.get('digest', {}).get('retry_days', 7))
    # Drop reissue posters: only movies released this year or later.
    min_year = datetime.now().year if CONFIG.get('digest', {}).get('skip_older_releases', True) else None
    
    poster_urls, crawl_details = downloader.get_recent_posters(
        num_pages=max_pages,
        stop_after_ids=known_ids,
        return_details=True
    )
    
    pending_urls = [u for u in tracker.get_pending() if u not in poster_urls]
    if pending_urls:
        print(f"\nRetrying {len(pending_urls)} poster(s) skipped on an earlier run")
    
    work = [(u, False) for u in poster_urls] + [(u, True) for u in pending_urls]
    if not work:
        print("ℹ️  No new posters since the last digest.")
        tracker.save()
        return
    
    print(f"\nPreparing digest for {len(work)} poster(s)")
    
    downloaded_paths: List[str] = []
    path_to_url: Dict[str, str] = {}
    path_to_info: Dict[str, Dict] = {}
    ignored_ids: List[str] = []
    retry_ids: List[str] = []
    
    for i, (url, is_retry) in enumerate(work, 1):
        final_attempt = is_retry and tracker.is_final_attempt(url, retry_days)
        label = " (last retry)" if final_attempt else " (retry)" if is_retry else ""
        print(f"\n[{i}/{len(work)}] Processing digest poster{label}: {url}")
        try:
            success, already_existed, save_path = downloader.process_poster_page(
                url,
                prompt_confirm=False,
                required_genres=required_genres,
                skip_existing=skip_existing,
                allow_small_fallback=final_attempt,
                min_release_year=min_year
            )
        except KeyboardInterrupt:
            print("\n✗ Digest interrupted by user")
            break
        except Exception as exc:
            # Network or site errors usually clear up; try again next run.
            print(f"✗ Error processing poster for digest: {exc}")
            (ignored_ids if final_attempt else retry_ids).append(url)
            continue
        
        if (success or already_existed) and save_path:
            if save_path not in downloaded_paths:
                downloaded_paths.append(save_path)
            path_to_url[save_path] = url
            if downloader.last_poster_info:
                path_to_info[save_path] = downloader.last_poster_info
        elif downloader.last_skip_reason in ('no_large_size', 'download_failed') and not final_attempt:
            retry_ids.append(url)
        else:
            ignored_ids.append(url)
    
    if retry_ids:
        print(f"\nℹ️  {len(retry_ids)} poster(s) will be retried for up to {retry_days} days")
        tracker.record_pending(retry_ids)
    if ignored_ids:
        tracker.record_ignored(ignored_ids)
    
    # Movies no database knows yet: have Claude look at the poster, so
    # horror is still kept out. Unclear ones go out tagged "Genre unknown".
    unknown = [p for p in downloaded_paths if not (path_to_info.get(p) or {}).get('genres')]
    if unknown:
        print(f"\nChecking {len(unknown)} poster(s) with no known genre by looking at the image")
        verdicts = classify_posters([
            {'id': str(i), 'path': p,
             'title': (path_to_info.get(p) or {}).get('title'),
             'year': (path_to_info.get(p) or {}).get('year')}
            for i, p in enumerate(unknown)
        ])
        for i, p in enumerate(unknown):
            info = path_to_info.setdefault(p, {})
            verdict = verdicts.get(str(i), {})
            if verdict.get('verdict') == 'horror':
                print(f"✗ BLOCKED from poster: {info.get('title')} looks like horror")
                downloaded_paths.remove(p)
                if path_to_url.get(p):
                    ignored_ids.append(path_to_url[p])
            elif verdict.get('verdict') == 'not_horror' and verdict.get('genres'):
                info['genres'] = verdict['genres']
                info['genre_source'] = 'poster'
                print(f"✓ {info.get('title')}: not horror ({', '.join(verdict['genres'])}, from poster)")
            else:
                info['genre_unknown'] = True
                print(f"  {info.get('title')}: genre still unknown, sending with a tag")
        if ignored_ids:
            tracker.record_ignored(ignored_ids)
    
    if not downloaded_paths:
        print("\nℹ️  No posters downloaded or already present for emailing.")
        tracker.save()
        return
    
    prefix = subject_prefix.strip()
    if prefix:
        print(f"\nUsing email subject prefix: {prefix}")
    
    sender = EmailSender()
    emails_sent, sent_paths = sender.send_poster_updates(
        downloaded_paths, subject_prefix=prefix, poster_info=path_to_info
    )
    
    # Only record posters actually emailed. Anything unsent stays unknown,
    # so the next run picks it up again (the crawl no longer stops early).
    urls_to_record = [path_to_url[p] for p in sent_paths if p in path_to_url]
    if urls_to_record:
        tracker.record_sent(urls_to_record)
    if emails_sent == 0:
        print("✗ Email delivery failed; these posters will be tried again next run.")
    tracker.save()


def process_movie_posters(downloader, movie_identifier, required_genres=None, auto_confirm=False, skip_existing=True):
    """
    Process all posters for a specific movie (all variants).
    
    Args:
        downloader: PosterDownloader instance
        movie_identifier: Path or URL to the movie poster page
        required_genres: List of required genres (AND logic) or None
        auto_confirm: Skip confirmation prompt when True
        skip_existing: Whether to skip already downloaded files
    """
    poster_urls, details = downloader.get_movie_posters(movie_identifier, return_details=True)
    
    if not poster_urls:
        print("✗ No posters found for that movie")
        return
    
    movie_title = details.get('movie_title', 'Unknown Movie')
    year = details.get('year', 'unknown')
    
    print(f"\nReady to process {len(poster_urls)} posters for {movie_title} ({year})")
    if required_genres:
        print(f"Genre filter: Movies must match ALL of: {', '.join(required_genres)}")
    print("Posters will be filtered by your genre blocklist settings")
    print()
    
    if not auto_confirm:
        response = input(f"Continue with batch processing? (yes/no): ").strip().lower()
        if response not in ['yes', 'y']:
            print("Cancelled by user")
            return
    
    print("\n" + "=" * 60)
    print(f"Starting batch processing for {movie_title}...")
    print("=" * 60)
    
    stats = {
        'total': len(poster_urls),
        'downloaded': 0,
        'already_downloaded': 0,
        'skipped': 0,
        'blocked': 0,
        'errors': 0
    }
    
    for i, url in enumerate(poster_urls, 1):
        print(f"\n[{i}/{stats['total']}] Processing: {url}")
        print("-" * 60)
        
        try:
            success, already_existed, _ = downloader.process_poster_page(
                url,
                prompt_confirm=False,
                required_genres=required_genres,
                skip_existing=skip_existing
            )
            if success:
                stats['downloaded'] += 1
            elif already_existed:
                stats['already_downloaded'] += 1
            else:
                stats['skipped'] += 1
        except KeyboardInterrupt:
            print("\n\n✗ Interrupted by user")
            break
        except Exception as e:
            print(f"✗ Error processing poster: {e}")
            stats['errors'] += 1
            continue
    
    print("\n" + "=" * 60)
    print(f"BATCH PROCESSING COMPLETE FOR {movie_title}")
    print("=" * 60)
    print(f"Total posters:        {stats['total']}")
    print(f"New downloads:        {stats['downloaded']}")
    print(f"Already downloaded:   {stats['already_downloaded']}")
    print(f"Skipped:              {stats['skipped']}")
    print(f"Errors:               {stats['errors']}")
    print("=" * 60)


def process_year_posters(downloader, year, required_genres=None, auto_confirm=False, skip_existing=True):
    """
    Process all posters from a specific year.
    
    Args:
        downloader: PosterDownloader instance
        year: Year to process (int)
        required_genres: List of required genres (AND logic) or None
        auto_confirm: If True, skip confirmation prompt (for command-line mode)
        skip_existing: Whether to skip already downloaded files (default: True)
    """
    # Get list of posters for the year
    poster_urls = downloader.get_year_posters(year)
    
    if not poster_urls:
        print(f"✗ No posters found for year {year}")
        return
    
    print(f"\nReady to process {len(poster_urls)} posters from {year}")
    if required_genres:
        print(f"Genre filter: Movies must match ALL of: {', '.join(required_genres)}")
    print("Posters will be filtered by your genre blocklist settings")
    print()
    
    if not auto_confirm:
        response = input(f"Continue with batch processing? (yes/no): ").strip().lower()
        if response not in ['yes', 'y']:
            print("Cancelled by user")
            return
    
    print("\n" + "=" * 60)
    print(f"Starting batch processing for {year}...")
    print("=" * 60)
    
    stats = {
        'total': len(poster_urls),
        'downloaded': 0,
        'already_downloaded': 0,
        'skipped': 0,
        'blocked': 0,
        'errors': 0
    }
    
    for i, url in enumerate(poster_urls, 1):
        print(f"\n[{i}/{stats['total']}] Processing: {url}")
        print("-" * 60)
        
        try:
            success, already_existed, _ = downloader.process_poster_page(
                url,
                prompt_confirm=False,
                required_genres=required_genres,
                skip_existing=skip_existing
            )
            if success:
                stats['downloaded'] += 1
            elif already_existed:
                stats['already_downloaded'] += 1
            else:
                stats['skipped'] += 1
        except KeyboardInterrupt:
            print("\n\n✗ Interrupted by user")
            break
        except Exception as e:
            print(f"✗ Error processing poster: {e}")
            stats['errors'] += 1
            continue
    
    # Final statistics
    print("\n" + "=" * 60)
    print(f"BATCH PROCESSING COMPLETE FOR {year}")
    print("=" * 60)
    print(f"Total posters:        {stats['total']}")
    print(f"New downloads:        {stats['downloaded']}")
    print(f"Already downloaded:   {stats['already_downloaded']}")
    print(f"Skipped:              {stats['skipped']}")
    print(f"Errors:               {stats['errors']}")
    print("=" * 60)


if __name__ == "__main__":
    main()
