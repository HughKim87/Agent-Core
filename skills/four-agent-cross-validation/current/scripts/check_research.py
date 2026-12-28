"""Check a research-only gate using evidence collected by the moderator."""

import hashlib
import ipaddress
import json
import sys
from urllib.parse import urlsplit


MODELS = {
    "gpt-6.2-sol",
    "gpt-6.3-astra",
    "claude-opus-5-6",
    "claude-sonnet-5-6",
}
LABELS = set("ABCD")
QUESTION_FIELDS = {"question", "corrections", "constraints", "criteria", "user_references"}


def check(packet):
    question = packet["common_input"]
    if not isinstance(question, dict) or not question.get("question") or question.keys() - QUESTION_FIELDS:
        raise ValueError("common input contains fields outside the user's question and scope")
    phase = packet["phase"]
    if phase == "prepare":
        return {"status": "input_checked"}
    if phase not in {"drafts", "assessment"}:
        raise ValueError("unknown research phase")

    drafts = packet["drafts"]
    if len(drafts) != 4 or {draft["label"] for draft in drafts} != LABELS:
        raise ValueError("four distinctly labeled drafts are required")
    if {draft["effective_model"] for draft in drafts} != MODELS:
        raise ValueError("four distinct verified models are required")
    session_ids = {draft["session_id"] for draft in drafts}
    if len(session_ids) != 4 or not all(session_ids):
        raise ValueError("four fresh draft sessions are required")

    frozen = {}
    model_by_label = {}
    for draft in drafts:
        label = draft["label"]
        if draft["status"] != "completed" or not draft["body"].strip():
            raise ValueError(f"{label}: draft did not complete")
        queries = draft["successful_queries"]
        if not isinstance(queries, list) or not any(query.strip() for query in queries):
            raise ValueError(f"{label}: no successful search")
        opened = set(draft["successfully_opened_urls"])
        cited = set(draft["cited_urls"])
        if not cited or not cited <= opened:
            raise ValueError(f"{label}: cited sources lack successful opening evidence")
        if any(not is_web_url(url) for url in opened):
            raise ValueError(f"{label}: evidence contains a non-web URL")
        frozen[label] = hashlib.sha256(draft["body"].encode("utf-8")).hexdigest()
        model_by_label[label] = draft["effective_model"]

    if phase == "drafts":
        return {"status": "ready_for_peer_review", "frozen_sha256": frozen}
    if packet["frozen_sha256"] != frozen:
        raise ValueError("drafts changed after they were frozen")

    reviews = packet["reviews"]
    if len(reviews) != 4 or {review["reviewer"] for review in reviews} != LABELS:
        raise ValueError("four separate peer reviewers are required")
    peer_sessions = {review["session_id"] for review in reviews}
    if len(peer_sessions) != 4 or not all(peer_sessions) or peer_sessions & session_ids:
        raise ValueError("peer review must use four new sessions")
    for review in reviews:
        label = review["reviewer"]
        if review["status"] != "completed":
            raise ValueError(f"{label}: peer assessment did not complete")
        expected_peers = {peer: frozen[peer] for peer in LABELS - {label}}
        if review["effective_model"] != model_by_label[label]:
            raise ValueError(f"{label}: reviewer model differs from the draft model")
        if review["received_sha256"] != expected_peers or set(review["reviewed"]) != expected_peers.keys():
            raise ValueError(f"{label}: expected three original peer drafts and three assessments")
    return {"status": "ready_for_synthesis", "directions": 12}


def is_web_url(value):
    url = urlsplit(value)
    if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
        return False
    host = url.hostname.rstrip(".")
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".onion"))


if __name__ == "__main__":
    try:
        print(json.dumps(check(json.load(sys.stdin))))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        print(json.dumps({"status": "incomplete", "reason": str(exc)}))
        sys.exit(1)
