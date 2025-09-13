# main.py
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Tuple

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from googleapiclient.discovery import build

from gmail import fetch_interview_emails, authenticate_gmail

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -----------------------------
# Helpers
# -----------------------------

KEYWORDS_OA = (
    r"\boa\b",
    r"online assessment",
    r"coding test",
    r"assessment",
    r"hacker ?rank",
    r"take[- ]home",
    r"code ?signal",
)
KEYWORDS_INTERVIEW = (
    r"interview",
    r"phone screen",
    r"technical screen",
    r"onsite",
    r"panel",
)

# things we don't want to show (e.g. your older prep placeholders)
EXCLUDE_TITLE_PREFIXES = (
    "prep:",
    "prep ",
    "practice",
    "task:",
    "reminder",
)

COMPANY_SEP_RE = re.compile(r"\s+[-–:]\s+")  # split on -, – or :
IS_OA_RE = re.compile("|".join(KEYWORDS_OA), re.IGNORECASE)
IS_INT_RE = re.compile("|".join(KEYWORDS_INTERVIEW), re.IGNORECASE)
EXCLUDE_PREFIX_RE = re.compile(r"|".join([re.escape(p) for p in EXCLUDE_TITLE_PREFIXES]), re.IGNORECASE)


def classify(title: str, description: str) -> Tuple[str, str]:
    """
    Returns (type_, company) with best-effort extraction.
    type_ in {"Interview", "OA", "Interview/OA"}
    """
    t = title or ""
    d = description or ""
    text = f"{t} {d}"

    # type
    if IS_OA_RE.search(text):
        type_ = "OA"
    elif IS_INT_RE.search(text):
        type_ = "Interview"
    else:
        type_ = "Interview/OA"

    # company (several heuristics)
    company = "Unknown"

    # a) common pattern: "Interview – Acme Corp." or "OA – Snowflake"
    if COMPANY_SEP_RE.search(t):
        parts = COMPANY_SEP_RE.split(t)
        # Assume company is the last chunk if the first chunk looks like a type label
        if parts:
            maybe_company = parts[-1].strip()
            # Avoid generic words
            if maybe_company and not IS_OA_RE.search(maybe_company) and not IS_INT_RE.search(maybe_company):
                company = maybe_company

    # b) "Interview at Company"
    if company == "Unknown":
        at_match = re.search(r"(?:at|with)\s+([A-Za-z0-9.&,'\-\s]+)$", t, re.IGNORECASE)
        if at_match:
            company = at_match.group(1).strip()

    # c) known OA platform + brand in text
    if company == "Unknown" and re.search(r"hacker ?rank", text, re.IGNORECASE):
        # Try to grab a proper noun before/after HackerRank mention
        # Quick heuristic for Snowflake cases
        if re.search(r"snowflake", text, re.IGNORECASE):
            company = "Snowflake"

    # d) clean up trailing artifacts
    company = re.sub(r"\s*\((?:remote|onsite|phone|virtual)\)\s*$", "", company, flags=re.IGNORECASE).strip()

    return type_, company or "Unknown"


def normalize_datetime(dt_str: str) -> str:
    """Normalize date strings so they dedupe reliably."""
    # Some events come as 'YYYY-MM-DD' (all-day). Convert to midnight UTC ISO.
    if len(dt_str) == 10 and dt_str.count("-") == 2:
        # Treat all-day as 00:00 UTC on that date
        return f"{dt_str}T00:00:00Z"
    return dt_str


def is_candidate_event(title: str, description: str) -> bool:
    """Keep only Interview/OA related events and drop obvious prep placeholders."""
    t = (title or "").strip()
    d = (description or "").strip()

    if not t:
        return False

    # Exclude obvious placeholders
    if EXCLUDE_PREFIX_RE.match(t):
        return False

    text = f"{t} {d}"
    return bool(IS_OA_RE.search(text) or IS_INT_RE.search(text))


# -----------------------------
# Routes
# -----------------------------

@app.get("/")
def root():
    return {"message": "Hello from SchedItUp backend!"}


@app.post("/emails")
def sync_emails():
    """On-demand trigger to fetch interview/OA emails and (optionally) add to Calendar."""
    try:
        fetch_interview_emails()
        return {"status": "ok", "message": "Emails synced"}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/events")
def get_calendar_events():
    """
    Returns future Interview/OA events from Google Calendar,
    de-duplicated, classified, cleaned, and sorted.
    """
    creds = authenticate_gmail()
    service = build("calendar", "v3", credentials=creds)

    # 'now' in UTC; include events from the last few hours just in case of timezone skew
    now_utc = datetime.now(timezone.utc) - timedelta(hours=3)
    time_min = now_utc.isoformat()

    events_result = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=time_min,
            maxResults=100,
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )

    items = events_result.get("items", [])
    cleaned: List[Dict] = []

    for ev in items:
        start_raw = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or ""
        start = normalize_datetime(start_raw)

        title = ev.get("summary", "") or ""
        description = ev.get("description", "") or ""

        # Only keep likely interview/OA events
        if not is_candidate_event(title, description):
            continue

        type_, company = classify(title, description)

        # Hide the "Unknown – OA" noise
        if type_ == "OA" and company == "Unknown":
            continue

        cleaned.append(
            {
                "title": title.strip() or "Interview/OA",
                "date": start,
                "company": company,
                "type": type_,
            }
        )

    # De-duplicate (title + date) case-insensitively
    seen: set[Tuple[str, str]] = set()
    unique: List[Dict] = []
    for e in cleaned:
        key = (e["title"].strip().lower(), e["date"])
        if key not in seen:
            seen.add(key)
            unique.append(e)

    # Sort by date ascending
    unique.sort(key=lambda x: x["date"])

    return JSONResponse(content=unique)