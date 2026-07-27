#!/usr/bin/env python3

import os
import smtplib
import datetime as dt
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import requests

PROJECTS = [
    "RZ 2022-DR-00018",
    "RZ FDP 2022-DR-00006",
]

TO_EMAIL = os.getenv("TO_EMAIL", "tcpipjd@gmail.com")

ARCGIS_ITEM_ID = "c4231362dd3d4a639e5eae1ddbdf81cd"
ARCGIS_ITEM_URL = (
    f"https://www.arcgis.com/sharing/rest/content/items/{ARCGIS_ITEM_ID}"
    "?f=json"
)

def normalize_record_number(record: str) -> str:
    return record.upper().replace(" ", "-").replace("--", "-").strip()

def last_two_days_utc():
    today = dt.datetime.now(dt.timezone.utc).date()
    return today - dt.timedelta(days=2)

def get_arcgis_feature_service_url():
    response = requests.get(ARCGIS_ITEM_URL, timeout=30)
    response.raise_for_status()
    item = response.json()
    url = item.get("url")
    if not url:
        raise RuntimeError("Could not find ArcGIS Feature Service URL.")
    return url.rstrip("/")

def find_field(fields, *candidates):
    field_names = {field["name"].lower(): field["name"] for field in fields}
    aliases = {
        field.get("alias", "").lower(): field["name"]
        for field in fields
        if field.get("alias")
    }
    for candidate in candidates:
        key = candidate.lower()
        if key in field_names:
            return field_names[key]
        if key in aliases:
            return aliases[key]
    for field in fields:
        name = field["name"].lower()
        alias = field.get("alias", "").lower()
        if any(candidate.lower() in name or candidate.lower() in alias for candidate in candidates):
            return field["name"]
    return None

def query_project(feature_service_url: str, project: str):
    layer_url = f"{feature_service_url}/0"
    metadata_response = requests.get(f"{layer_url}?f=json", timeout=30)
    metadata_response.raise_for_status()
    layer = metadata_response.json()
    fields = layer.get("fields", [])
    record_field = find_field(fields, "Record ID", "record_id", "recordid", "record number")
    submitted_field = find_field(fields, "Submitted Date", "submitted_date", "submit date")
    accepted_field = find_field(fields, "Accepted Date", "accepted_date")
    status_field = find_field(fields, "Record Status", "record_status", "status")
    status_date_field = find_field(fields, "Record Status Date", "record_status_date", "status date")
    website_field = find_field(fields, "Website", "url", "link")
    if not record_field:
        raise RuntimeError("Could not identify Record ID field.")
    normalized = normalize_record_number(project)
    variants = {
        project,
        project.replace(" ", "-"),
        normalized,
        normalized.replace("RZ-FDP", "RZ FDP"),
    }
    where_parts = []
    for variant in variants:
        escaped = variant.replace("'", "''")
        where_parts.append(f"UPPER({record_field}) = UPPER('{escaped}')")
    params = {
        "f": "json",
        "where": " OR ".join(where_parts),
        "outFields": "*",
        "returnGeometry": "false",
        "resultRecordCount": 50,
    }
    response = requests.get(f"{layer_url}/query", params=params, timeout=30)
    response.raise_for_status()
    data = response.json()
    features = data.get("features", [])
    events = []
    for feature in features:
        attrs = feature.get("attributes", {})
        events.append(
            {
                "source": "Fairfax County PLUS Zoning Applications",
                "project": project,
                "record_id": attrs.get(record_field),
                "submitted_date": attrs.get(submitted_field) if submitted_field else None,
                "accepted_date": attrs.get(accepted_field) if accepted_field else None,
                "record_status": attrs.get(status_field) if status_field else None,
                "record_status_date": attrs.get(status_date_field) if status_date_field else None,
                "website": attrs.get(website_field) if website_field else None,
                "raw": attrs,
            }
        )
    return events

def arcgis_millis_to_date(value):
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / 1000, tz=dt.timezone.utc).date()
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except ValueError:
            return None
    return None

def is_recent_event(event):
    start = last_two_days_utc()
    candidate_dates = [
        arcgis_millis_to_date(event.get("submitted_date")),
        arcgis_millis_to_date(event.get("accepted_date")),
        arcgis_millis_to_date(event.get("record_status_date")),
    ]
    return any(date_value is not None and date_value >= start for date_value in candidate_dates)

def format_date(value):
    date_value = arcgis_millis_to_date(value)
    return date_value.isoformat() if date_value else "not listed"

def send_email(subject, body):
    gmail_user = os.environ["GMAIL_USER"]
    gmail_app_pass = os.environ["GMAIL_APP_PASS"]
    message = MIMEMultipart()
    message["From"] = gmail_user
    message["To"] = TO_EMAIL
    message["Subject"] = subject
    message.attach(MIMEText(body, "plain"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(gmail_user, gmail_app_pass)
        server.sendmail(gmail_user, [TO_EMAIL], message.as_string())

def build_email_body(events):
    lines = [
        "Fairfax County PLUS monitor found recent activity.",
        "",
        f"Lookback window: last two days as of {dt.datetime.now(dt.timezone.utc).date().isoformat()} UTC",
        "",
    ]
    for event in events:
        lines.extend(
            [
                f"Project: {event.get('project')}",
                f"Record ID: {event.get('record_id')}",
                f"Submitted Date: {format_date(event.get('submitted_date'))}",
                f"Accepted Date: {format_date(event.get('accepted_date'))}",
                f"Record Status: {event.get('record_status') or 'not listed'}",
                f"Record Status Date: {format_date(event.get('record_status_date'))}",
                f"Website: {event.get('website') or 'not listed'}",
                f"Source: {event.get('source')}",
                "-" * 60,
            ]
        )
    return "\n".join(lines)

def main():
    feature_service_url = get_arcgis_feature_service_url()
    recent_events = []
    for project in PROJECTS:
        events = query_project(feature_service_url, project)
        for event in events:
            if is_recent_event(event):
                recent_events.append(event)
    if recent_events:
        subject = "Fairfax PLUS rezoning activity detected"
        body = build_email_body(recent_events)
        send_email(subject, body)
        print(f"Sent notification for {len(recent_events)} recent event(s).")
    else:
        print("No recent PLUS activity found.")

if __name__ == "__main__":
    main()
