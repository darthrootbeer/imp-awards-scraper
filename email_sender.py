#!/usr/bin/env python3
"""
Email notification system for IMP Awards Poster Downloader
Sends daily digest emails with poster thumbnails and links to full-size images

Version: 1.3.0
"""

import html as html_lib
import os
import smtplib
import json
import time
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from datetime import date, datetime
from pathlib import Path
from dotenv import load_dotenv
from PIL import Image
import io
import yaml
from typing import List, Dict, Optional, Tuple, Any

# Load environment variables
load_dotenv()

# ============================================================
# CONFIGURATION LOADING
# ============================================================

CONFIG_FILE = 'config.yaml'

def load_config():
    """Load unified configuration from config.yaml"""
    default_config = {
        'files': {
            'email_tracking': 'email_tracking.json'
        },
        'email': {
            'max_size_mb': 20,
            'thumbnail_max_width': 800,
            'jpeg_quality': 85,
            'max_retries': 3,
            'retry_delay_seconds': 5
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
            print(f"Warning: Could not load {CONFIG_FILE}: {e}, using defaults")
    
    return default_config

CONFIG = load_config()

# Email tracking file
EMAIL_TRACKING_FILE = CONFIG['files']['email_tracking']

# Email configuration (from config.yaml, env vars used for secrets)
DEFAULT_SMTP_SERVER = 'smtp.gmail.com'
DEFAULT_SMTP_PORT = 587
DEFAULT_MAX_SIZE_MB = CONFIG['email']['max_size_mb']
GMAIL_HARD_LIMIT_MB = 22  # encoded size; Gmail's real cap is 25 MB
# Inline images are base64 encoded, which grows them by about a third.
BASE64_GROWTH = 4 / 3
# Room for headers, the HTML body and MIME boundaries per poster.
PER_POSTER_OVERHEAD_BYTES = 8 * 1024

# Image settings (from config.yaml)
THUMBNAIL_MAX_WIDTH = CONFIG['email']['thumbnail_max_width']
JPEG_QUALITY = CONFIG['email']['jpeg_quality']

# Retry settings (from config.yaml)
MAX_EMAIL_RETRIES = CONFIG['email']['max_retries']
EMAIL_RETRY_DELAY = CONFIG['email']['retry_delay_seconds']

# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format='%(message)s'
)
logger = logging.getLogger(__name__)

# ============================================================
# EMAIL SENDER CLASS
# ============================================================

class EmailSender:
    """Handles email notifications for newly downloaded posters."""
    
    def __init__(self):
        """Initialize email sender with configuration from environment variables."""
        self.smtp_server = os.getenv('SMTP_SERVER', DEFAULT_SMTP_SERVER)
        self.smtp_port = int(os.getenv('SMTP_PORT', str(DEFAULT_SMTP_PORT)))
        self.username = os.getenv('SMTP_USERNAME', '')
        self.password = os.getenv('SMTP_PASSWORD', '')
        self.email_from = os.getenv('EMAIL_FROM', self.username)
        self.email_to = os.getenv('EMAIL_TO', self.username)
        # Gmail rejects messages over 25 MB after encoding, so never go above
        # GMAIL_HARD_LIMIT_MB even if the environment asks for more.
        requested_mb = float(os.getenv('EMAIL_MAX_SIZE_MB') or DEFAULT_MAX_SIZE_MB)
        self.max_size_mb = min(requested_mb, GMAIL_HARD_LIMIT_MB)
        self._thumb_cache: Dict[str, Optional[bytes]] = {}
        
        if not self.username or not self.password:
            raise ValueError(
                "Email credentials not configured. Please set SMTP_USERNAME and SMTP_PASSWORD in .env file.\n"
                "See EMAIL_SETUP.md for detailed setup instructions."
            )
    
    def load_email_tracking(self) -> Dict[str, Any]:
        """
        Load tracking data of which posters have been emailed.
        
        Returns:
            Dictionary containing sent_posters list and last_sent timestamp
        """
        if os.path.exists(EMAIL_TRACKING_FILE):
            try:
                with open(EMAIL_TRACKING_FILE, 'r') as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"Could not load email tracking: {e}")
        
        return {'sent_posters': [], 'last_sent': None}
    
    def save_email_tracking(self, tracking_data: Dict[str, Any]) -> None:
        """
        Save tracking data of sent posters.
        
        Args:
            tracking_data: Dictionary with sent_posters and last_sent
        """
        try:
            with open(EMAIL_TRACKING_FILE, 'w') as f:
                json.dump(tracking_data, f, indent=2)
        except Exception as e:
            logger.warning(f"Could not save email tracking: {e}")
    
    def mark_posters_as_sent(self, poster_files: List[str]) -> None:
        """
        Mark posters as sent in tracking file.
        
        Args:
            poster_files: List of poster file paths that were sent
        """
        tracking = self.load_email_tracking()
        tracking['sent_posters'].extend(poster_files)
        tracking['last_sent'] = datetime.now().isoformat()
        self.save_email_tracking(tracking)
    
    def get_unsent_posters(self, all_posters: List[str]) -> List[str]:
        """
        Filter out posters that have already been emailed.
        
        Args:
            all_posters: List of poster file paths
            
        Returns:
            List of unsent poster file paths
        """
        tracking = self.load_email_tracking()
        sent_set = set(tracking['sent_posters'])
        return [p for p in all_posters if p not in sent_set]
    
    def create_thumbnail(self, image_path: str, max_width: int = THUMBNAIL_MAX_WIDTH) -> Optional[bytes]:
        """
        Create thumbnail from image file.
        
        Args:
            image_path: Path to original image
            max_width: Maximum width for thumbnail (maintains aspect ratio)
            
        Returns:
            Bytes of thumbnail image (JPEG) or None if failed
        """
        try:
            with Image.open(image_path) as img:
                # Calculate new dimensions maintaining aspect ratio
                width, height = img.size
                if width > max_width:
                    new_width = max_width
                    new_height = int((max_width / width) * height)
                    img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
                
                # Convert to RGB if necessary (for JPEG)
                if img.mode in ('RGBA', 'P'):
                    img = img.convert('RGB')
                
                # Save to bytes
                thumb_bytes = io.BytesIO()
                img.save(thumb_bytes, format='JPEG', quality=JPEG_QUALITY)
                thumb_bytes.seek(0)
                return thumb_bytes.read()
        except Exception as e:
            logger.warning(f"  Warning: Could not create thumbnail for {image_path}: {e}")
            return None
    
    def extract_poster_metadata(self, filename: str) -> Dict[str, str]:
        """
        Extract metadata from poster filename.
        
        Format: 2025_tron_ares_XXLG_2025x3000.jpg
        
        Args:
            filename: Poster filename
            
        Returns:
            Dictionary with year, movie_name, resolution, dimensions, poster_number
        """
        # Remove extension and split
        name = Path(filename).stem
        parts = name.split('_')
        
        if len(parts) < 3:
            return {
                'year': 'Unknown',
                'movie_name': name,
                'resolution': 'Unknown',
                'dimensions': '',
                'poster_number': ''
            }
        
        year = parts[0]
        dimensions = parts[-1]  # Last part is dimensions
        resolution = parts[-2]  # Second to last is resolution
        
        # Everything in between is the movie name
        movie_name_parts = parts[1:-2]
        movie_name = ' '.join(movie_name_parts).replace('_', ' ').title()
        
        # Extract poster number if it exists (e.g., ver2, ver12)
        poster_number = ''
        for part in reversed(movie_name_parts):
            if part.startswith('ver'):
                poster_number = part.replace('ver', '#')
                break
        
        return {
            'year': year,
            'movie_name': movie_name,
            'resolution': resolution,
            'dimensions': dimensions,
            'poster_number': poster_number if poster_number else '#1'
        }
    
    def construct_source_url(self, filename: str) -> Optional[str]:
        """
        Construct the IMP Awards source URL for the full-size poster.
        
        Format: http://www.impawards.com/2025/posters/tron_ares_xxlg.jpg
        
        Args:
            filename: Poster filename
            
        Returns:
            Full URL to source image or None
        """
        name = Path(filename).stem
        parts = name.split('_')
        
        if len(parts) < 3:
            return None
        
        year = parts[0]
        # Reconstruct the base name with resolution suffix
        # Remove year prefix and dimensions suffix
        middle_parts = parts[1:-1]  # Everything except year and dimensions
        base_name = '_'.join(middle_parts).lower()
        
        return f"http://www.impawards.com/{year}/posters/{base_name}.jpg"
    
    def get_thumbnail(self, poster_file: str) -> Optional[bytes]:
        """Create a thumbnail once and reuse it for sizing and sending."""
        if poster_file not in self._thumb_cache:
            self._thumb_cache[poster_file] = self.create_thumbnail(poster_file)
        return self._thumb_cache[poster_file]

    def estimate_message_bytes(self, poster_file: str) -> int:
        """Size this poster adds to the sent email, after encoding."""
        thumb = self.get_thumbnail(poster_file)
        thumb_len = len(thumb) if thumb else 0
        return int(thumb_len * BASE64_GROWTH) + PER_POSTER_OVERHEAD_BYTES

    # ------------------------------------------------------------------ #
    # Grouping and batching
    # ------------------------------------------------------------------ #

    def group_posters(self, poster_files: List[str],
                      poster_info: Optional[Dict[str, Dict]] = None) -> List[List[str]]:
        """
        Group posters by movie, keeping the site's order of first appearance.
        Within a movie, posters are sorted by their poster number.
        """
        poster_info = poster_info or {}
        groups: Dict[str, List[str]] = {}
        for poster_file in poster_files:
            info = poster_info.get(poster_file) or {}
            fallback = self.extract_poster_metadata(poster_file)
            key = info.get('movie_key') or (
                f"{info.get('title') or fallback['movie_name']}|{info.get('year') or fallback['year']}"
            )
            groups.setdefault(key, []).append(poster_file)

        def number(poster_file: str) -> int:
            info = poster_info.get(poster_file) or {}
            try:
                return int(info.get('poster_number') or 0)
            except (TypeError, ValueError):
                return 0

        return [sorted(files, key=number) for files in groups.values()]

    def batch_posters_by_size(self, poster_files: List[str],
                              poster_info: Optional[Dict[str, Dict]] = None) -> List[List[str]]:
        """
        Split posters into emails that each stay under the size limit.

        Sizes are measured from the real thumbnails that get attached,
        including base64 growth, so a batch never goes over Gmail's cap.
        A movie's posters stay in the same email whenever they fit; a movie
        too big for one email is split across emails.
        """
        max_size_bytes = int(self.max_size_mb * 1024 * 1024)
        existing = []
        for poster_file in poster_files:
            if os.path.exists(poster_file):
                existing.append(poster_file)
            else:
                logger.warning(f"  Poster file not found, skipping: {poster_file}")

        batches: List[List[str]] = []
        current_batch: List[str] = []
        current_size = 0

        for group in self.group_posters(existing, poster_info):
            sizes = [self.estimate_message_bytes(p) for p in group]
            group_size = sum(sizes)
            # Start a new email if the whole movie fits there but not here.
            if current_batch and current_size + group_size > max_size_bytes and group_size <= max_size_bytes:
                batches.append(current_batch)
                current_batch, current_size = [], 0
            for poster_file, size in zip(group, sizes):
                if current_batch and current_size + size > max_size_bytes:
                    batches.append(current_batch)
                    current_batch, current_size = [], 0
                current_batch.append(poster_file)
                current_size += size

        if current_batch:
            batches.append(current_batch)

        return batches

    # ------------------------------------------------------------------ #
    # HTML
    # ------------------------------------------------------------------ #

    # Light colors are inline so every mail app shows them. Apple Mail and
    # iOS Mail read the <style> block and switch to the dark colors.
    DARK_MODE_CSS = """
    :root { color-scheme: light dark; supported-color-schemes: light dark; }
    @media (prefers-color-scheme: dark) {
      .bg { background-color: #111111 !important; }
      .card { background-color: #1c1c1e !important; border-color: #2c2c2e !important; }
      .text { color: #f2f2f7 !important; }
      .muted { color: #a1a1a6 !important; }
      .link { color: #64a8ff !important; }
      .tag { background-color: #3d3200 !important; color: #ffd60a !important; }
    }
    """

    def create_email_html(self, poster_files: List[str], batch_num: int = 1,
                          total_batches: int = 1,
                          poster_info: Optional[Dict[str, Dict]] = None) -> str:
        """
        Create the HTML email body: one card per movie, with its posters
        side by side, a plain-language release date and dark mode colors.

        Image Content-IDs are poster0, poster1... in the order of poster_files.
        """
        poster_info = poster_info or {}
        esc = html_lib.escape
        cid_for = {p: f'poster{i}' for i, p in enumerate(poster_files)}
        groups = self.group_posters(poster_files, poster_info)

        text = 'color: #1c1c1e;'
        muted = 'color: #6e6e73;'
        link = 'color: #0a66d8; text-decoration: none;'

        heading = 'IMP Awards Daily Update'
        if total_batches > 1:
            heading += f' ({batch_num} of {total_batches})'
        n_posters, n_movies = len(poster_files), len(groups)
        count_line = (f'{n_posters} poster{"s" if n_posters != 1 else ""} · '
                      f'{n_movies} movie{"s" if n_movies != 1 else ""}')

        parts = [
            '<!DOCTYPE html><html><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            '<meta name="color-scheme" content="light dark">',
            '<meta name="supported-color-schemes" content="light dark">',
            f'<style>{self.DARK_MODE_CSS}</style></head>',
            '<body class="bg" style="margin: 0; padding: 0; background-color: #f2f2f7;">',
            '<table role="presentation" class="bg" width="100%" cellpadding="0" cellspacing="0" '
            'style="background-color: #f2f2f7;"><tr><td align="center" style="padding: 16px 10px;">',
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            'style="max-width: 640px; table-layout: fixed; font-family: -apple-system, Helvetica, Arial, sans-serif;">',
            f'<tr><td style="padding: 4px 6px 14px;">'
            f'<div class="text" style="{text} font-size: 22px; font-weight: 700;">{heading}</div>'
            f'<div class="muted" style="{muted} font-size: 14px; margin-top: 2px;">'
            f'{datetime.now().strftime("%A, %B %-d")} · {count_line}</div>',
        ]

        if n_movies > 3:
            names = []
            for group in groups:
                title, _ = self._title_year(group[0], poster_info)
                extra = f' ({len(group)})' if len(group) > 1 else ''
                names.append(esc(f'{title}{extra}'))
            parts.append(f'<div class="muted" style="{muted} font-size: 14px; margin-top: 8px; '
                         f'line-height: 1.5;">{" · ".join(names)}</div>')
        parts.append('</td></tr>')

        for group in groups:
            parts.append(self._movie_card(group, poster_info, cid_for))

        parts.append(f'<tr><td class="muted" style="{muted} font-size: 12px; padding: 10px 6px;">'
                     f'Sent by the IMP Awards poster digest. Tap a poster for the full-size image.'
                     f'</td></tr>')
        parts.append('</table></td></tr></table></body></html>')
        return '\n'.join(parts)

    def _title_year(self, poster_file: str, poster_info: Dict[str, Dict]) -> Tuple[str, str]:
        info = poster_info.get(poster_file) or {}
        fallback = self.extract_poster_metadata(poster_file)
        return str(info.get('title') or fallback['movie_name']), str(info.get('year') or fallback['year'])

    def _movie_card(self, group: List[str], poster_info: Dict[str, Dict],
                    cid_for: Dict[str, str]) -> str:
        """One movie: title, tags, date and genres, then its posters."""
        esc = html_lib.escape
        first = poster_info.get(group[0]) or {}
        title, year = self._title_year(group[0], poster_info)
        text = 'color: #1c1c1e;'
        muted = 'color: #6e6e73;'
        link = 'color: #0a66d8; text-decoration: none;'
        tag_style = ('background-color: #fff4cc; color: #7a5b00; font-size: 12px; font-weight: 600; '
                     'padding: 2px 8px; border-radius: 10px; display: inline-block; margin: 6px 6px 0 0;')

        tags = []
        if any(str((poster_info.get(p) or {}).get('poster_number')) == '1' for p in group):
            tags.append('First poster')
        if len(group) > 1:
            tags.append(f'{len(group)} new posters')
        if any((poster_info.get(p) or {}).get('small_only') for p in group):
            tags.append('Small size only')
        if first.get('genre_unknown'):
            tags.append('Genre unknown')

        details = []
        release = self.describe_release(first.get('release_date'))
        if release:
            details.append(release)
        if first.get('genres'):
            genre_text = ', '.join(first['genres'])
            if first.get('genre_source') == 'poster':
                genre_text += ' (guessed from poster)'
            details.append(genre_text)

        out = [
            '<tr><td style="padding: 0 0 14px;">',
            '<table role="presentation" class="card" width="100%" cellpadding="0" cellspacing="0" '
            'style="background-color: #ffffff; border: 1px solid #e5e5ea; border-radius: 12px;">',
            '<tr><td style="padding: 14px 14px 6px;">',
            f'<div class="text" style="{text} font-size: 18px; font-weight: 700;">'
            f'{esc(title)} <span class="muted" style="{muted} font-weight: 400;">({esc(year)})</span></div>',
        ]
        if tags:
            out.append(''.join(f'<span class="tag" style="{tag_style}">{esc(t)}</span>' for t in tags))
        if details:
            out.append(f'<div class="muted" style="{muted} font-size: 14px; margin-top: 6px;">'
                       f'{esc(" · ".join(details))}</div>')
        out.append('</td></tr>')

        # Posters: full width when alone, two per row when there are several.
        per_row = 1 if len(group) == 1 else 2
        out.append('<tr><td style="padding: 4px 8px 12px;">'
                   '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
                   'style="table-layout: fixed;">')
        for row_start in range(0, len(group), per_row):
            out.append('<tr>')
            row = group[row_start:row_start + per_row]
            for poster_file in row:
                out.append(self._poster_cell(poster_file, poster_info, cid_for, per_row))
            if len(row) < per_row:
                out.append(f'<td width="{100 // per_row}%"></td>')
            out.append('</tr>')
        out.append('</table></td></tr>')

        page_url = first.get('page_url')
        if page_url:
            out.append(f'<tr><td style="padding: 0 14px 14px; font-size: 13px;">'
                       f'<a class="link" href="{esc(page_url)}" style="{link}">'
                       f'All posters for this movie on IMP Awards</a></td></tr>')
        out.append('</table></td></tr>')
        return '\n'.join(out)

    def _poster_cell(self, poster_file: str, poster_info: Dict[str, Dict],
                     cid_for: Dict[str, str], per_row: int) -> str:
        esc = html_lib.escape
        info = poster_info.get(poster_file) or {}
        fallback = self.extract_poster_metadata(poster_file)
        title, _ = self._title_year(poster_file, poster_info)
        number, total = info.get('poster_number'), info.get('poster_total')
        label = (f'Poster {number} of {total}' if number and total
                 else f'Poster #{number}' if number else f'Poster {fallback["poster_number"]}')
        dimensions = info.get('dimensions') or fallback['dimensions']
        image_url = info.get('image_url') or self.construct_source_url(poster_file)
        muted = 'color: #6e6e73;'
        # An exact pixel width plus max-width keeps Apple Mail from drawing
        # the image wider than its cell and cropping it (seen 2026-11-30).
        px = 600 if per_row == 1 else 290
        img = (f'<img src="cid:{cid_for[poster_file]}" width="{px}" alt="{esc(title)}, {esc(label)}" '
               f'style="display: block; width: 100%; max-width: {px}px; height: auto; '
               f'border: 0; border-radius: 6px;">')
        if image_url:
            img = f'<a href="{esc(image_url)}">{img}</a>'
        # A movie's only poster needs no "Poster 1 of 1" label.
        caption = str(dimensions) if str(total) == '1' else f'{label} · {dimensions}'
        return (f'<td width="{100 // per_row}%" valign="top" style="padding: 6px;">{img}'
                f'<div class="muted" style="{muted} font-size: 12px; margin-top: 4px;">'
                f'{esc(caption)}</div></td>')

    @staticmethod
    def describe_release(value: Optional[str], today: Optional[date] = None) -> Optional[str]:
        """
        Release date in plain words: 'Out today', 'Out in 3 days · Dec 4',
        'Out now · since Nov 26', or 'Out Jan 13, 2027' when it is far off.
        """
        if not value:
            return None
        try:
            released = datetime.strptime(value, '%Y-%m-%d').date()
        except ValueError:
            return f'Out {value}'
        today = today or date.today()
        days = (released - today).days
        short = released.strftime('%b %-d')
        full = released.strftime('%b %-d, %Y')
        if days == 0:
            return 'Out today'
        if days == 1:
            return 'Out tomorrow'
        if 1 < days <= 60:
            return f'Out in {days} days · {short if released.year == today.year else full}'
        if days > 60:
            return f'Out {full}'
        if days >= -60:
            return f'Out now · since {short if released.year == today.year else full}'
        return f'Released {full}'

    def send_email_batch(self, poster_files: List[str], batch_num: int = 1,
                         total_batches: int = 1, subject_prefix: str = "",
                         poster_info: Optional[Dict[str, Dict]] = None) -> bool:
        """
        Send one email with a batch of posters, with retry logic.
        
        Args:
            poster_files: List of poster file paths to include
            batch_num: Current batch number (for subject line)
            total_batches: Total number of batches
            
        Returns:
            True if sent successfully, False otherwise
        """
        for attempt in range(1, MAX_EMAIL_RETRIES + 1):
            try:
                # Create message
                msg = MIMEMultipart('related')
                
                # Subject
                date_str = datetime.now().strftime("%B %d, %Y")
                poster_count = len(poster_files)
                count_token = f"[{poster_count}]"
                if total_batches > 1:
                    subject = f"{count_token} • IMP Update {date_str} ({batch_num} of {total_batches})"
                else:
                    subject = f"{count_token} • IMP Update {date_str}"
                if subject_prefix:
                    subject = f"{subject_prefix.strip()} {subject}".strip()
                
                msg['Subject'] = subject
                msg['From'] = self.email_from
                msg['To'] = self.email_to
                
                # Create HTML body
                html_body = self.create_email_html(poster_files, batch_num, total_batches, poster_info)
                msg.attach(MIMEText(html_body, 'html'))
                
                # Attach thumbnails as inline images
                for i, poster_file in enumerate(poster_files):
                    thumbnail_data = self.get_thumbnail(poster_file)
                    if thumbnail_data:
                        image = MIMEImage(thumbnail_data)
                        image.add_header('Content-ID', f'<poster{i}>')
                        image.add_header('Content-Disposition', 'inline')
                        msg.attach(image)
                
                # Send email
                logger.info(f"\nSending email {batch_num}/{total_batches}...")
                logger.info(f"  To: {self.email_to}")
                logger.info(f"  Subject: {subject}")
                
                with smtplib.SMTP(self.smtp_server, self.smtp_port, timeout=30) as server:
                    server.starttls()
                    server.login(self.username, self.password)
                    server.send_message(msg)
                
                logger.info(f"  ✓ Email sent successfully!")
                return True
                
            except Exception as e:
                if attempt < MAX_EMAIL_RETRIES:
                    wait_time = EMAIL_RETRY_DELAY * attempt
                    logger.warning(f"  ✗ Error sending email (attempt {attempt}/{MAX_EMAIL_RETRIES}): {e}")
                    logger.info(f"  Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    logger.error(f"  ✗ Failed to send email after {MAX_EMAIL_RETRIES} attempts: {e}")
                    logger.error("  Troubleshooting:")
                    logger.error("  1. Check your email credentials in .env file")
                    logger.error("  2. For Gmail, use an App Password (not your regular password)")
                    logger.error("  3. Verify SMTP_SERVER and SMTP_PORT are correct")
                    logger.error("  4. Check your internet connection")
                    return False
        
        return False
    
    def send_poster_updates(self, poster_files: List[str], subject_prefix: str = "",
                            poster_info: Optional[Dict[str, Dict]] = None) -> Tuple[int, List[str]]:
        """
        Send email updates for new posters with batching support.
        
        Args:
            poster_files: List of poster file paths
            subject_prefix: Optional prefix for email subject (e.g. [TEST])
            
        Returns:
            Tuple of (number of emails sent successfully, list of paths actually emailed)
        """
        if not poster_files:
            logger.info("No new posters to email")
            return 0, []
        
        # Filter to only unsent posters
        unsent_posters = self.get_unsent_posters(poster_files)
        
        if not unsent_posters:
            logger.info(f"All {len(poster_files)} posters have already been emailed")
            return 0, []
        
        logger.info(f"\n{'='*60}")
        logger.info(f"PREPARING EMAIL UPDATE")
        logger.info(f"{'='*60}")
        logger.info(f"New posters to email: {len(unsent_posters)}")
        
        # Batch posters by size
        batches = self.batch_posters_by_size(unsent_posters, poster_info)
        total_batches = len(batches)
        
        if total_batches > 1:
            logger.info(f"Posters will be sent in {total_batches} emails ({self.max_size_mb}MB limit per email)")
        
        # Send each batch; collect paths we actually emailed
        emails_sent = 0
        sent_paths: List[str] = []
        for batch_num, batch in enumerate(batches, 1):
            if self.send_email_batch(batch, batch_num, total_batches, subject_prefix=subject_prefix,
                                     poster_info=poster_info):
                emails_sent += 1
                self.mark_posters_as_sent(batch)
                sent_paths.extend(batch)
            else:
                # Keep going: one failed email should not hold back the rest.
                # Unsent posters are picked up again on the next run.
                logger.warning(f"  Email {batch_num} failed; continuing with the next one")
        
        logger.info(f"\n{'='*60}")
        logger.info(f"EMAIL UPDATE COMPLETE")
        logger.info(f"{'='*60}")
        logger.info(f"Emails sent: {emails_sent}/{total_batches}")
        logger.info(f"Posters delivered: {len(sent_paths) if emails_sent == total_batches else 'Partial'}")
        logger.info(f"{'='*60}\n")
        
        return emails_sent, sent_paths


# ============================================================
# TEST FUNCTION
# ============================================================

def test_email_sender() -> None:
    """Test function to verify email configuration."""
    try:
        sender = EmailSender()
        logger.info(f"Email sender configured:")
        logger.info(f"  SMTP Server: {sender.smtp_server}:{sender.smtp_port}")
        logger.info(f"  From: {sender.email_from}")
        logger.info(f"  To: {sender.email_to}")
        logger.info(f"  Max size per email: {sender.max_size_mb}MB")
        logger.info(f"\n✓ Email sender ready!")
    except ValueError as e:
        logger.error(f"\n✗ Configuration error: {e}")
        logger.error("Please check your .env file and see EMAIL_SETUP.md for help.")
        return


if __name__ == "__main__":
    test_email_sender()
