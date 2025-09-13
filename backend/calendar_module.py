from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
import os.path
from datetime import datetime, timedelta

# Calendar API scope
SCOPES = ['https://www.googleapis.com/auth/calendar.events']

def authenticate_calendar():
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)
        return creds
    raise Exception("token.json not found. Run Gmail auth first.")

def create_calendar_event(summary, description, start_time):
    creds = authenticate_calendar()
    service = build('calendar', 'v3', credentials=creds)

    event = {
        'summary': summary,
        'description': description,
        'start': {
            'dateTime': start_time.isoformat(),
            'timeZone': 'America/Los_Angeles',  # Change this to your actual time zone
        },
        'end': {
            'dateTime': (start_time + timedelta(hours=1)).isoformat(),
            'timeZone': 'America/Los_Angeles',
        },
    }

    created_event = service.events().insert(calendarId='primary', body=event).execute()
    print(f"✅ Event created: {created_event.get('htmlLink')}")
    return created_event