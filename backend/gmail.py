# gmail.py
import os
import base64
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional, Tuple

import dateparser
from dateparser.search import search_dates
import spacy
from bs4 import BeautifulSoup

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# --- Config ---
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]
USER_TZ = os.environ.get("USER_TZ", "America/Los_Angeles")  # set your tz via env if needed
GMAIL_QUERY = (
    'newer_than:120d '
    '(subject:interview OR subject:"online assessment" OR subject:hackerrank OR '
    'subject:"coding test" OR subject:assessment OR subject:"phone screen" OR subject:onsite)'
)
MAX_MESSAGES = 50

# Load spaCy model once
try:
    nlp = spacy.load("en_core_web_sm")
except Exception:
    nlp = None  # If model missing, we’ll fall back to heuristics


# ---------- Auth ----------
def authenticate_gmail():
    creds: Optional[Credentials] = None
    token_path = Path("token.json")
    creds_path = Path("credentials.json")

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json())

    return creds


# ---------- Utilities ----------
OA_PAT = re.compile(
    r"\b(oa|online assessment|assessment|coding test|hackerrank|codesignal|take[- ]home)\b",
    re.IGNORECASE,
)
INT_PAT = re.compile(
    r"\b(interview|phone screen|technical screen|onsite|panel)\b", re.IGNORECASE
)

SEP_RE = re.compile(r"\s*[-–:]\s*")
AT_WITH_RE = re.compile(r"(?:at|with)\s+([A-Za-z0-9.&,'\-\s]+)$", re.IGNORECASE)

DEADLINE_WORDS = re.compile(r"(deadline|due|by|complete by|submit by|finish by)", re.IGNORECASE)
IN_X_DAYS = re.compile(r"(?:in|within|have)\s+(\d{1,2})\s+day", re.IGNORECASE)
BY_DATE_WINDOW = 80  # window of characters to search around "by"/"deadline"

KNOWN_COMPANY_HINTS = {
    "snowflake": "Snowflake",
    "google": "Google",
    "amazon": "Amazon",
    "meta": "Meta",
    "facebook": "Meta",
    "palantir": "Palantir",
    "microsoft": "Microsoft",
    "netflix": "Netflix",
}


def extract_body_from_payload(payload) -> str:
    """Pick text/plain if available; else strip HTML to text; else snippet."""
    parts = payload.get("parts", [])
    body_text = ""

    def decode(b64: str) -> str:
        return base64.urlsafe_b64decode(b64.encode("utf-8")).decode("utf-8", errors="ignore")

    # Walk the tree
    stack = parts[:] if parts else []
    while stack:
        part = stack.pop()
        mime = part.get("mimeType")
        data = part.get("body", {}).get("data")
        if part.get("parts"):
            stack.extend(part["parts"])
        if data:
            text = decode(data)
            if mime == "text/plain":
                return text
            if mime == "text/html" and not body_text:
                soup = BeautifulSoup(text, "html.parser")
                body_text = soup.get_text(separator="\n").strip()

    if not body_text:
        body_text = payload.get("snippet", "")

    return body_text or ""


def classify_type(subject: str, body: str) -> str:
    text = f"{subject} {body}"
    if OA_PAT.search(text):
        return "OA"
    if INT_PAT.search(text):
        return "Interview"
    return "Interview/OA"


def extract_company_spacy(text: str) -> Optional[str]:
    if not nlp:
        return None
    doc = nlp(text)
    for ent in doc.ents:
        if ent.label_ == "ORG":
            return ent.text.strip()
    return None


def smart_company(subject: str, body: str, event_type: str) -> str:
    subj = subject or ""
    txt = f"{subject}\n{body}".lower()

    # Known hints
    for k, proper in KNOWN_COMPANY_HINTS.items():
        if k in txt:
            return proper

    # Pattern "Interview – Company" or "OA – Company"
    if SEP_RE.search(subj):
        parts = SEP_RE.split(subj)
        if parts:
            maybe = parts[-1].strip()
            if maybe and not OA_PAT.search(maybe) and not INT_PAT.search(maybe):
                return maybe

    # Pattern "Interview at/with Company"
    m = AT_WITH_RE.search(subj)
    if m:
        return m.group(1).strip()

    # spaCy ORG from subject first, then body
    comp = extract_company_spacy(subj) or extract_company_spacy(body)
    if comp:
        return comp

    return "Unknown"


def pick_future_datetime(candidates: List[datetime]) -> Optional[datetime]:
    now = datetime.now(timezone.utc)
    future = [d.astimezone(timezone.utc) if d.tzinfo else d.replace(tzinfo=timezone.utc) for d in candidates if d > now]
    if not future:
        return None
    # choose earliest future date
    future.sort()
    return future[0]


def parse_email_date(subject: str, body: str, event_type: str) -> Optional[datetime]:
    """
    Try hard to get a reasonable datetime:
    - explicit dates anywhere
    - 'deadline/due/by <date>'
    - 'in/within X days' / 'you have X days'
    Returns timezone-aware datetime in USER_TZ (or UTC), defaulting:
      * Interview: +45min slot, keep parsed time if present (default 10:00)
      * OA: due date at 17:00 if only date found (or +X days)
    """
    text = f"{subject}\n{body}"

    # 0) “in/within X days” -> compute date
    m = IN_X_DAYS.search(text)
    if m:
        days = int(m.group(1))
        base = datetime.now(timezone.utc)
        dt = base + timedelta(days=days)
        # OA defaults to 17:00, Interview to 10:00
        hour = 17 if event_type == "OA" else 10
        return dt.astimezone(timezone.utc).replace(hour=hour, minute=0, second=0, microsecond=0)

    # 1) Look near deadline/due/by words first
    around_matches: List[datetime] = []
    for match in DEADLINE_WORDS.finditer(text):
        start = max(0, match.start() - BY_DATE_WINDOW)
        end = min(len(text), match.end() + BY_DATE_WINDOW)
        window = text[start:end]
        found = search_dates(
            window,
            settings={"PREFER_DATES_FROM": "future", "RETURN_AS_TIMEZONE_AWARE": True},
        )
        if found:
            around_matches.extend([dt for _, dt in found])

    if around_matches:
        dt = pick_future_datetime(around_matches)
        if dt:
            return dt

    # 2) Anywhere in the email
    any_matches: List[datetime] = []
    found_any = search_dates(
        text, settings={"PREFER_DATES_FROM": "future", "RETURN_AS_TIMEZONE_AWARE": True}
    )
    if found_any:
        any_matches.extend([dt for _, dt in found_any])
        dt = pick_future_datetime(any_matches)
        if dt:
            return dt

    # 3) Couldn’t find a date -> for OA, do NOT create event unless we have a due hint
    return None


def event_exists(service, title: str, start_dt: datetime) -> bool:
    """Avoid duplicates by checking same title in a 2h window around start."""
    time_min = (start_dt - timedelta(hours=2)).isoformat()
    time_max = (start_dt + timedelta(hours=2)).isoformat()
    resp = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True,
            orderBy="startTime",
            q=title,
        )
        .execute()
    )
    for ev in resp.get("items", []):
        if ev.get("summary", "").strip().lower() == title.strip().lower():
            return True
    return False


def create_calendar_event(creds, title: str, start_dt: datetime, event_type: str, description: str = "") -> Optional[str]:
    service = build("calendar", "v3", credentials=creds)

    # Normalize timezone
    # Use user TZ; ensure start_dt is aware in that TZ
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)
    # Google expects local dateTime + timeZone string
    end_dt = start_dt + timedelta(minutes=45 if event_type == "Interview" else 90)

    # De-dupe
    if event_exists(service, title, start_dt):
        print(f"↩  Skipping duplicate: {title} @ {start_dt.isoformat()}")
        return None

    body = {
        "summary": title,
        "description": description or "",
        "start": {"dateTime": start_dt.isoformat(), "timeZone": USER_TZ},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": USER_TZ},
    }

    try:
        ev = service.events().insert(calendarId="primary", body=body).execute()
        return ev.get("htmlLink")
    except Exception as e:
        print(f" Failed to create event: {e}")
        return None


# ---------- Main entry ----------
def fetch_interview_emails() -> List[Dict]:
    """
    Pull likely Interview/OA emails and create calendar events when we have a date.
    Returns a list of created (or attempted) items for UI logging.
    """
    creds = authenticate_gmail()
    gmail = build("gmail", "v1", credentials=creds)

    results = gmail.users().messages().list(userId="me", q=GMAIL_QUERY, maxResults=MAX_MESSAGES).execute()
    messages = results.get("messages", [])

    if not messages:
        print("No messages found.")
        return []

    created: List[Dict] = []

    for msg in messages:
        msg_data = gmail.users().messages().get(userId="me", id=msg["id"]).execute()
        payload = msg_data.get("payload", {})
        headers = payload.get("headers", [])

        subject = next((h["value"] for h in headers if h["name"].lower() == "subject"), "")
        sender = next((h["value"] for h in headers if h["name"].lower() == "from"), "")
        body = extract_body_from_payload(payload)

        # Type + company
        event_type = classify_type(subject, body)
        company = smart_company(subject, body, event_type)

        # Don’t clutter with Unknown OAs
        if event_type == "OA" and company == "Unknown":
            print("Skipping OA with unknown company.")
            continue

        # Date
        dt = parse_email_date(subject, body, event_type)
        if not dt:
            print(" Skipping: No valid date found in this email.\n")
            continue

        # If only a date (no time), set sensible defaults
        if dt.hour == 0 and dt.minute == 0 and dt.second == 0:
            # Interviews default to 10:00, OAs to 17:00
            default_hour = 17 if event_type == "OA" else 10
            dt = dt.replace(hour=default_hour, minute=0, second=0, microsecond=0)

        # Title & creation
        title = f"{event_type} – {company}"
        link = create_calendar_event(creds, title, dt, event_type, description=body)

        if link:
            print(f" Event created: {link}")
            created.append(
                {
                    "title": title,
                    "date": dt.isoformat(),
                    "company": company,
                    "type": event_type,
                }
            )

    return created