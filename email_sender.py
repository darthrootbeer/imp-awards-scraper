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
from datetime import datetime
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

    def batch_posters_by_size(self, poster_files: List[str]) -> List[List[str]]:
        """
        Split posters into emails that each stay under the size limit.

        Sizes are measured from the real thumbnails that get attached,
        including base64 growth, so a batch never goes over Gmail's cap.
        A single poster too large on its own still gets its own email.
        """
        batches: List[List[str]] = []
        current_batch: List[str] = []
        current_size = 0
        max_size_bytes = int(self.max_size_mb * 1024 * 1024)

        for poster_file in poster_files:
            if not os.path.exists(poster_file):
                logger.warning(f"  Poster file not found, skipping: {poster_file}")
                continue

            size = self.estimate_message_bytes(poster_file)
            if current_batch and current_size + size > max_size_bytes:
                batches.append(current_batch)
                current_batch, current_size = [], 0
            current_batch.append(poster_file)
            current_size += size

        if current_batch:
            batches.append(current_batch)

        return batches

    def create_email_html(self, poster_files: List[str], batch_num: int = 1,
                          total_batches: int = 1,
                          poster_info: Optional[Dict[str, Dict]] = None) -> str:
        """
        Create the HTML email body with thumbnails and details.

        Uses the real title, release date and genres collected while
        downloading. Falls back to the file name when details are missing.
        """
        poster_info = poster_info or {}
        esc = html_lib.escape
        muted = 'color: #666; margin: 2px 0; font-size: 14px;'
        html_parts = ['<html><body style="font-family: Arial, sans-serif; max-width: 640px;">']

        heading = 'IMP Awards Daily Update'
        if total_batches > 1:
            heading += f' ({batch_num} of {total_batches})'
        count = len(poster_files)
        html_parts.append(f'<h2 style="margin-bottom: 4px;">{heading}</h2>')
        html_parts.append(
            f'<p style="{muted}">{datetime.now().strftime("%A, %B %d, %Y")} · '
            f'{count} poster{"s" if count != 1 else ""}</p>'
        )

        # A contents list lets a busy day be skimmed before scrolling.
        if count > 3:
            items = []
            for poster_file in poster_files:
                info = poster_info.get(poster_file) or {}
                fallback = self.extract_poster_metadata(poster_file)
                items.append(f'<li>{esc(str(info.get("title") or fallback["movie_name"]))}</li>')
            html_parts.append(f'<ul style="{muted} padding-left: 18px;">{"".join(items)}</ul>')
        html_parts.append('<hr style="border: 0; border-top: 1px solid #ddd; margin: 16px 0;">')

        for i, poster_file in enumerate(poster_files):
            info = poster_info.get(poster_file) or {}
            fallback = self.extract_poster_metadata(poster_file)
            title = info.get('title') or fallback['movie_name']
            year = info.get('year') or fallback['year']
            number = info.get('poster_number')
            total = info.get('poster_total')
            if number and total:
                poster_label = f'Poster {number} of {total}'
            elif number:
                poster_label = f'Poster #{number}'
            else:
                poster_label = f'Poster {fallback["poster_number"]}'
            dimensions = info.get('dimensions') or fallback['dimensions']
            image_url = info.get('image_url') or self.construct_source_url(poster_file)
            page_url = info.get('page_url')

            html_parts.append(f'<h3 style="margin: 0 0 4px;">{esc(str(title))} ({esc(str(year))})</h3>')
            details = [poster_label]
            release = self.format_release_date(info.get('release_date'))
            if release:
                details.append(f'Out {release}')
            if info.get('genres'):
                details.append(', '.join(info['genres']))
            html_parts.append(f'<p style="{muted}">{esc(" · ".join(details))}</p>')
            if info.get('small_only'):
                html_parts.append(f'<p style="{muted}">Only a small size was posted after a week of checking.</p>')

            cid = f'poster{i}'
            img = (f'<img src="cid:{cid}" style="max-width: 600px; width: 100%; height: auto; '
                   f'display: block; margin: 10px 0;" alt="{esc(str(title))}">')
            if image_url:
                html_parts.append(f'<a href="{esc(image_url)}" target="_blank">{img}</a>')
            else:
                html_parts.append(img)
            links = []
            if image_url:
                links.append(f'<a href="{esc(image_url)}">Full size ({esc(str(dimensions))})</a>')
            if page_url:
                links.append(f'<a href="{esc(page_url)}">Poster page on IMP Awards</a>')
            if links:
                html_parts.append(f'<p style="font-size: 13px; margin: 0;">{" · ".join(links)}</p>')
            html_parts.append('<hr style="border: 0; border-top: 1px solid #ddd; margin: 20px 0;">')

        html_parts.append('<p style="color: #999; font-size: 12px;">Sent by the IMP Awards poster digest.</p>')
        html_parts.append('</body></html>')

        return '\n'.join(html_parts)

    @staticmethod
    def format_release_date(value: Optional[str]) -> Optional[str]:
        """Turn 2027-11-26 into 'Nov 26, 2027'. Returns None if missing."""
        if not value:
            return None
        try:
            return datetime.strptime(value, '%Y-%m-%d').strftime('%b %d, %Y').replace(' 0', ' ')
        except ValueError:
            return value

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
        batches = self.batch_posters_by_size(unsent_posters)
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
