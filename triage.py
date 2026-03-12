"""
Ticket Triage Agent — Vercel Serverless Function
=================================================
Endpoint: GET/POST /api/triage
Cron: 8am + 8pm EST (configured in vercel.json)
On-demand: POST /api/triage or visit /api/triage in browser

Pulls YOUR open Freshdesk tickets, matches against resolved/closed tickets,
classifies issues, and drafts responses or escalation recommendations.
Returns JSON results. Never replies to customers directly.

Environment Variables (set in Vercel dashboard → Settings → Environment Variables):
    FRESHDESK_API_KEY     - Your Freshdesk API key
    FRESHDESK_DOMAIN      - Your Freshdesk subdomain (default: gohighlevelassist)
    FRESHDESK_AGENT_ID    - Your Freshdesk agent ID (default: 155014160586)
    CLICKUP_API_KEY       - Your ClickUp API key
    ANTHROPIC_API_KEY     - Anthropic API key for Claude-based classification
    CRON_SECRET           - (Optional) Secret to protect cron endpoint
"""

import os
import json
import time
import re
import logging
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler

import requests as http_requests

try:
    from anthropic import Anthropic
    HAS_ANTHROPIC = True
except ImportError:
    HAS_ANTHROPIC = False

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
log = logging.getLogger("triage")
logging.basicConfig(level=logging.INFO)

FRESHDESK_API_KEY = os.getenv("FRESHDESK_API_KEY", "")
FRESHDESK_DOMAIN = os.getenv("FRESHDESK_DOMAIN", "gohighlevelassist")
FRESHDESK_AGENT_ID = os.getenv("FRESHDESK_AGENT_ID", "155014160586")
CLICKUP_API_KEY = os.getenv("CLICKUP_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CRON_SECRET = os.getenv("CRON_SECRET", "")

PRIORITY_MAP = {1: "Low", 2: "Medium", 3: "High", 4: "Urgent"}
PRIORITY_SORT = {"Urgent": 0, "High": 1, "Medium": 2, "Low": 3}
STATUS_MAP = {2: "Open", 3: "Pending", 4: "Resolved", 5: "Closed"}


# ---------------------------------------------------------------------------
# Freshdesk Client
# ---------------------------------------------------------------------------
class FreshdeskClient:
    def __init__(self, domain: str, api_key: str, agent_id: str = ""):
        self.base = f"https://{domain}.freshdesk.com/api/v2"
        self.auth = (api_key, "X")
        self.agent_id = agent_id
        self.session = http_requests.Session()
        self.session.auth = self.auth
        self.session.headers.update({"Content-Type": "application/json"})

    def _get(self, endpoint: str, params: dict = None):
        url = f"{self.base}/{endpoint}"
        for attempt in range(3):
            resp = self.session.get(url, params=params, timeout=30)
            if resp.status_code == 429:
                retry_after = int(resp.headers.get("Retry-After", 30))
                log.warning(f"Rate limited. Waiting {retry_after}s (attempt {attempt+1}/3)")
                time.sleep(retry_after)
                continue
            resp.raise_for_status()
            return resp.json()
        raise Exception(f"Rate limited after 3 retries on {endpoint}")

    def get_my_tickets_by_status(self, status: str, page_limit: int = 5) -> list:
        status_codes = {"open": 2, "pending": 3, "resolved": 4, "closed": 5}
        code = status_codes.get(status.lower())
        if not code:
            raise ValueError(f"Unknown status: {status}")

        all_tickets = []
        for page in range(1, page_limit + 1):
            if self.agent_id:
                query = f'"agent_id:{self.agent_id} AND status:{code}"'
            else:
                query = f'"status:{code}"'
            tickets = self._get("search/tickets", params={"query": query, "page": page})
            results = tickets.get("results", [])
            all_tickets.extend(results)
            if len(results) < 30:
                break
            time.sleep(0.3)
        return all_tickets

    def get_all_tickets_by_status(self, status: str, page_limit: int = 5) -> list:
        status_codes = {"open": 2, "pending": 3, "resolved": 4, "closed": 5}
        code = status_codes.get(status.lower())
        if not code:
            raise ValueError(f"Unknown status: {status}")

        all_tickets = []
        for page in range(1, page_limit + 1):
            query = f'"status:{code}"'
            tickets = self._get("search/tickets", params={"query": query, "page": page})
            results = tickets.get("results", [])
            all_tickets.extend(results)
            if len(results) < 30:
                break
            time.sleep(0.3)
        return all_tickets


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
PHONE_KEYWORDS = [
    "call", "caller id", "voicemail", "ivr", "ring", "phone", "inbound",
    "outbound", "dial", "routing", "sip", "number porting", "provision",
    "did", "forwarding", "missed call", "call quality", "audio"
]
EMAIL_KEYWORDS = [
    "email", "spf", "dkim", "dmarc", "deliverability", "bounce", "smtp",
    "domain auth", "reputation", "inbox", "spam filter", "sending",
    "mailgun", "sendgrid", "dns", "mx record", "unsubscribe"
]
TWILIO_KEYWORDS = [
    "a2p", "10dlc", "carrier block", "stir/shaken", "toll-free verification",
    "sms delivery", "mms", "twilio", "carrier", "registration", "tcr",
    "messaging service", "short code", "campaign", "brand registration",
    "number purchase", "regulatory bundle", "trust hub"
]
DEV_KEYWORDS = [
    "bug", "error", "api", "500", "crash", "broken", "not working",
    "unexpected", "regression", "null", "timeout", "platform issue",
    "code", "endpoint", "webhook", "404", "503", "glitch", "ui broken"
]


def classify_keyword(subject: str, description: str) -> str:
    text = f"{subject} {description}".lower()
    scores = {
        "Carrier/Twilio Escalation": sum(1 for k in TWILIO_KEYWORDS if k in text),
        "Dev Escalation": sum(1 for k in DEV_KEYWORDS if k in text),
        "Phone Issue": sum(1 for k in PHONE_KEYWORDS if k in text),
        "Email Issue": sum(1 for k in EMAIL_KEYWORDS if k in text),
    }
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "Other"


def classify_and_draft_with_claude(client, ticket: dict, resolved_summaries: str) -> dict:
    subject = ticket.get("subject", "")
    description = ticket.get("description_text", "") or ticket.get("description", "")
    priority = PRIORITY_MAP.get(ticket.get("priority", 1), "Low")
    ticket_id = ticket.get("id", "unknown")

    prompt = f"""You are a ticket triage agent for a Senior Customer Support Specialist on the ISV (Phone and Email) team at GoHighLevel.
The specialist helps GoHighLevel (HighLevel / GHL) users with phone and email issues via Freshdesk (gohighlevelassist.freshdesk.com).
Escalation paths: Twilio (carrier issues), ClickUp (internal dev bugs/issues).

Here is an OPEN ticket that needs triage:

TICKET ID: {ticket_id}
SUBJECT: {subject}
PRIORITY: {priority}
DESCRIPTION:
{description[:3000]}

---

Here are summaries of RESOLVED tickets that may contain relevant solutions:

{resolved_summaries[:8000]}

---

Perform these tasks and return ONLY valid JSON (no markdown, no code fences):

1. "category": Classify into exactly one: "Phone Issue", "Email Issue", "Carrier/Twilio Escalation", "Dev Escalation", or "Other"

2. "recommendation": One of: "Solve", "Escalate to Twilio", "Escalate to Devs", "Needs Manual Review"

3. "draft_response":
   - If "Solve": Write a professional, empathetic customer-facing reply the specialist can copy-paste into Freshdesk. Be specific with troubleshooting steps.
   - If "Escalate to Twilio": Write a detailed escalation summary for the Twilio support portal. Include: the customer's account/sub-account details from the ticket, the specific phone/SMS issue, any troubleshooting already attempted, what resolution is needed from Twilio.
   - If "Escalate to Devs": Write a ClickUp task with: title, description of the bug/issue, steps to reproduce if available, customer impact, and priority recommendation (urgent/high/normal/low).
   - If "Needs Manual Review": Write a brief 2-3 sentence summary of what the ticket is about and why it needs manual review.

4. "similar_resolved_ticket": If you found a matching resolved ticket, give its ID and subject. Otherwise "None found".

5. "confidence": "High", "Medium", or "Low" based on how well the past resolution matches this ticket.

6. "escalation_type": "None", "Twilio", "ClickUp Dev", or "Manual"

Return JSON with exactly these keys: category, recommendation, draft_response, similar_resolved_ticket, confidence, escalation_type"""

    try:
        response = client.messages.create(
            model="claude-sonnet-4-5-20250929",
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}]
        )
        text = response.content[0].text.strip()
        text = re.sub(r"^```json\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        return json.loads(text)
    except Exception as e:
        log.error(f"Claude classification failed for ticket {ticket_id}: {e}")
        cat = classify_keyword(subject, description)
        rec_map = {
            "Carrier/Twilio Escalation": "Escalate to Twilio",
            "Dev Escalation": "Escalate to Devs",
            "Phone Issue": "Needs Manual Review",
            "Email Issue": "Needs Manual Review",
            "Other": "Needs Manual Review",
        }
        return {
            "category": cat,
            "recommendation": rec_map.get(cat, "Needs Manual Review"),
            "draft_response": f"Auto-classification failed ({e}). Review manually.",
            "similar_resolved_ticket": "None found",
            "confidence": "Low",
            "escalation_type": "Manual",
        }


# ---------------------------------------------------------------------------
# Build knowledge base
# ---------------------------------------------------------------------------
def build_resolved_summaries(resolved_tickets: list) -> str:
    summaries = []
    for t in resolved_tickets[:150]:
        tid = t.get("id", "?")
        subj = t.get("subject", "No subject")
        desc = (t.get("description_text", "") or "")[:400]
        summaries.append(f"[Ticket #{tid}] {subj}\n{desc}")
    return "\n---\n".join(summaries)


# ---------------------------------------------------------------------------
# Main triage pipeline
# ---------------------------------------------------------------------------
def run_triage() -> dict:
    if not FRESHDESK_API_KEY:
        return {"error": "FRESHDESK_API_KEY not configured"}

    fd = FreshdeskClient(FRESHDESK_DOMAIN, FRESHDESK_API_KEY, FRESHDESK_AGENT_ID)

    # Step 1: Pull your open + pending tickets
    open_tickets = fd.get_my_tickets_by_status("open")
    pending_tickets = fd.get_my_tickets_by_status("pending")
    all_open = open_tickets + pending_tickets

    if not all_open:
        return {
            "status": "ok",
            "message": "No open or pending tickets in your queue.",
            "total": 0,
            "results": [],
            "timestamp": datetime.now(timezone.utc).isoformat()
        }

    # Step 2: Build knowledge base from resolved/closed
    resolved_tickets = fd.get_all_tickets_by_status("resolved")
    closed_tickets = fd.get_all_tickets_by_status("closed")
    knowledge_base = resolved_tickets + closed_tickets
    resolved_summaries = build_resolved_summaries(knowledge_base)

    # Step 3-5: Classify, match, draft
    claude_client = None
    ai_mode = False
    if HAS_ANTHROPIC and ANTHROPIC_API_KEY:
        claude_client = Anthropic(api_key=ANTHROPIC_API_KEY)
        ai_mode = True

    results = []
    for ticket in all_open:
        tid = ticket.get("id", "?")
        subject = ticket.get("subject", "No subject")
        status = STATUS_MAP.get(ticket.get("status", 2), "Open")
        priority = PRIORITY_MAP.get(ticket.get("priority", 1), "Low")

        if claude_client:
            result = classify_and_draft_with_claude(claude_client, ticket, resolved_summaries)
        else:
            desc = ticket.get("description_text", "") or ticket.get("description", "")
            cat = classify_keyword(subject, desc)
            rec_map = {
                "Carrier/Twilio Escalation": "Escalate to Twilio",
                "Dev Escalation": "Escalate to Devs",
                "Phone Issue": "Needs Manual Review",
                "Email Issue": "Needs Manual Review",
                "Other": "Needs Manual Review",
            }
            result = {
                "category": cat,
                "recommendation": rec_map.get(cat, "Needs Manual Review"),
                "draft_response": "Keyword-only mode. Add ANTHROPIC_API_KEY for AI drafts.",
                "similar_resolved_ticket": "None found",
                "confidence": "Low",
                "escalation_type": "Manual",
            }

        results.append({
            "ticket_id": tid,
            "subject": subject,
            "status": status,
            "priority": priority,
            "category": result.get("category", "Other"),
            "recommendation": result.get("recommendation", "Needs Manual Review"),
            "draft_response": result.get("draft_response", ""),
            "similar_resolved_ticket": result.get("similar_resolved_ticket", "None found"),
            "confidence": result.get("confidence", "Low"),
            "escalation_type": result.get("escalation_type", "Manual"),
        })

        time.sleep(0.5)  # rate limit safety

    # Sort by priority
    results.sort(key=lambda r: PRIORITY_SORT.get(r["priority"], 99))

    # Summary counts
    total = len(results)
    solvable = sum(1 for r in results if r["recommendation"] == "Solve")
    twilio_esc = sum(1 for r in results if r["recommendation"] == "Escalate to Twilio")
    dev_esc = sum(1 for r in results if r["recommendation"] == "Escalate to Devs")
    manual = sum(1 for r in results if r["recommendation"] == "Needs Manual Review")
    high_conf = sum(1 for r in results if r["confidence"] == "High")

    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ai_mode": ai_mode,
        "knowledge_base_size": len(knowledge_base),
        "summary": {
            "total": total,
            "solvable": solvable,
            "solvable_high_confidence": high_conf,
            "escalate_twilio": twilio_esc,
            "escalate_devs": dev_esc,
            "needs_manual_review": manual,
        },
        "results": results,
    }


# ---------------------------------------------------------------------------
# Vercel serverless handler
# ---------------------------------------------------------------------------
class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        # Optional: verify cron secret
        if CRON_SECRET:
            auth_header = self.headers.get("Authorization", "")
            if auth_header != f"Bearer {CRON_SECRET}":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Unauthorized"}).encode())
                return

        try:
            result = run_triage()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result, indent=2).encode())
        except Exception as e:
            log.error(f"Triage failed: {e}")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())
