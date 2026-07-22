import os
import sys
import time
import random
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import Flask, request, jsonify, g

# =========================================================
# LOGGING
# =========================================================
# Everything goes to stdout with a timestamp + level + message.
# Railway's "Deployments -> Logs" tab captures stdout directly, so this
# is all that's needed to see what's happening in real time there.
# PYTHONUNBUFFERED=1 (set in railway.json) makes sure Python doesn't
# buffer these lines before they reach Railway.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("wp-checker")

# =========================================================
# CONFIG
# =========================================================

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
    "Referer": "https://www.google.com/",
}

EXCLUDE_WORDS = [
    "feedspot",
    "facebook.com",
    "twitter.com",
    "x.com",
    "pinterest.com",
    "linkedin.com",
    "instagram.com",
]

# Fewer workers than the local test script (5 instead of 10) so we look
# less like a bot-net hitting sites all at once. Adjustable via env var.
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", 5))

# Random delay (seconds) inserted before each site check to spread out
# requests instead of firing them all in the same instant.
MIN_DELAY = float(os.environ.get("MIN_DELAY", 0.5))
MAX_DELAY = float(os.environ.get("MAX_DELAY", 1.5))

# Simple shared-secret auth so random internet traffic can't hit your
# Railway URL and run this for free. Set API_KEY in Railway's env vars,
# then n8n must send the same value in the "X-API-Key" header.
API_KEY = os.environ.get("API_KEY", "")

session = requests.Session()
session.headers.update(HEADERS)

app = Flask(__name__)


# =========================================================
# REQUEST LOGGING (every hit shows up in Railway logs)
# =========================================================
@app.before_request
def _log_request_start():
    g.request_id = uuid.uuid4().hex[:8]
    g.start_time = time.time()
    logger.info(
        "[%s] --> %s %s from %s",
        g.request_id, request.method, request.path, request.remote_addr,
    )


@app.after_request
def _log_request_end(response):
    duration = time.time() - g.get("start_time", time.time())
    logger.info(
        "[%s] <-- %s %s %s in %.2fs",
        g.get("request_id", "--------"),
        request.method, request.path, response.status_code, duration,
    )
    return response


# =========================================================
# STEP 1 : Extract all unique website links from a source page
# =========================================================
def extract_links(source_url):
    links = []
    seen = set()

    if not source_url:
        return links

    logger.info("Fetching source page: %s", source_url)

    try:
        resp = session.get(source_url, timeout=15)
        resp.raise_for_status()
        html = resp.text
    except requests.exceptions.RequestException as e:
        logger.error("Failed to fetch source page %s: %s", source_url, e)
        return links

    soup = BeautifulSoup(html, "html.parser")

    for a in soup.find_all("a", href=True):
        href = a["href"]

        if not href.startswith("http"):
            continue

        if any(word in href.lower() for word in EXCLUDE_WORDS):
            continue

        parsed = urlparse(href)
        netloc = parsed.netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]

        base_url = f"{parsed.scheme}://{netloc}"

        if base_url not in seen:
            seen.add(base_url)
            links.append(base_url)

    logger.info("Extracted %d unique links from %s", len(links), source_url)
    return links


# =========================================================
# STEP 2 : Parse pubDates out of an RSS/XML feed response
# =========================================================
def extract_post_dates(feed_text, limit=10):
    dates = []

    try:
        soup = BeautifulSoup(feed_text, "xml")
    except Exception:
        return dates

    for item in soup.find_all("item"):
        pubdate_tag = item.find("pubDate")
        if not pubdate_tag:
            continue

        raw = pubdate_tag.get_text(strip=True)

        try:
            dt = datetime.strptime(raw, "%a, %d %b %Y %H:%M:%S %z")
            dates.append(dt.strftime("%d %b %Y"))
        except ValueError:
            continue

        if len(dates) >= limit:
            break

    return dates


# =========================================================
# STEP 3 : Check if a site is WordPress (Feed -> WP JSON)
# =========================================================
def check_wordpress(url):
    # Small randomized delay so requests aren't all fired at the exact
    # same instant across the thread pool.
    time.sleep(random.uniform(MIN_DELAY, MAX_DELAY))

    url = url.rstrip("/")

    result = {
        "website": url,
        "wordpress": False,
        "reason": "Not WordPress",
        "last_post_dates": [],
    }

    try:
        # -----------------------
        # Check 1 : RSS Feed
        # -----------------------
        feed_url = urljoin(url + "/", "feed/")
        feed = session.get(feed_url, timeout=20, allow_redirects=True)

        if feed.status_code == 200:
            try:
                soup = BeautifulSoup(feed.text, "xml")
                generator = soup.find("generator")

                if generator:
                    generator_text = generator.get_text(strip=True).lower()

                    if "wordpress" in generator_text:
                        result["wordpress"] = True
                        result["reason"] = "Feed Generator"
                        result["last_post_dates"] = extract_post_dates(feed.text)
                        logger.info("WORDPRESS   %s (feed generator)", url)
                        return result
            except Exception:
                pass

        # -----------------------
        # Check 2 : wp-json
        # -----------------------
        api_url = urljoin(url + "/", "wp-json/")
        api = session.get(api_url, timeout=20, allow_redirects=True)

        if api.status_code == 200:
            try:
                data = api.json()

                if isinstance(data, dict) and ("name" in data or "namespaces" in data):
                    result["wordpress"] = True
                    result["reason"] = "WP JSON"

                    if feed.status_code == 200:
                        result["last_post_dates"] = extract_post_dates(feed.text)

                    logger.info("WORDPRESS   %s (wp-json)", url)
                    return result

            except ValueError:
                pass

        logger.info("NOT-WP      %s", url)
        return result

    except requests.exceptions.Timeout:
        result["reason"] = "Timeout"
        logger.warning("TIMEOUT     %s", url)
        return result

    except requests.exceptions.ConnectionError:
        result["reason"] = "Connection Error"
        logger.warning("CONN-ERROR  %s", url)
        return result

    except requests.exceptions.RequestException as e:
        result["reason"] = str(e)
        logger.warning("REQ-ERROR   %s (%s)", url, e)
        return result


# =========================================================
# CORE RUNNER : shared by every route
# =========================================================
def run_check(websites):
    """Run check_wordpress across a list of websites concurrently.
    Returns ONE flat list of result dicts — wordpress:true/false is
    left in each item. Splitting into "wordpress" vs "non-wordpress"
    buckets happens in n8n, not here.
    """
    results = []

    if not websites:
        return results

    logger.info("Starting check on %d site(s) with %d workers", len(websites), MAX_WORKERS)
    started = time.time()

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_site = {
            executor.submit(check_wordpress, site): site for site in websites
        }

        for future in as_completed(future_to_site):
            site = future_to_site[future]
            try:
                data = future.result()
            except Exception as e:
                logger.error("Unhandled error checking %s: %s", site, e)
                data = {
                    "website": site,
                    "wordpress": False,
                    "reason": f"Unhandled error: {e}",
                    "last_post_dates": [],
                }
            results.append(data)

    wp_count = sum(1 for r in results if r.get("wordpress"))
    elapsed = time.time() - started
    logger.info(
        "Finished checking %d site(s) in %.1fs -> %d WordPress / %d not",
        len(results), elapsed, wp_count, len(results) - wp_count,
    )

    return results


def _check_auth():
    """Returns None if OK, otherwise a (response, status) tuple to return."""
    if API_KEY:
        incoming_key = request.headers.get("X-API-Key", "")
        if incoming_key != API_KEY:
            logger.warning("Unauthorized request to %s from %s", request.path, request.remote_addr)
            return jsonify({"error": "Unauthorized"}), 401
    return None


# =========================================================
# ROUTES
# =========================================================
@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "endpoints": "/fetch-from-source, /validate-non-wordpress-sites"
    })


@app.route("/health", methods=["GET"])
def health():
    # Railway (and n8n, if you want) can hit this to confirm the app is
    # alive. No auth required on purpose so it stays a fast, cheap check.
    return jsonify({"status": "ok", "time": datetime.utcnow().isoformat()}), 200


@app.route("/fetch-from-source", methods=["POST"])
def fetch_from_source():
    """Takes ONE source link, extracts every site linked from it, checks
    each one for WordPress (with recent post dates if it is one), and
    returns the flat results list. n8n decides what's WordPress vs not."""
    auth_error = _check_auth()
    if auth_error:
        return auth_error

    body = request.get_json(silent=True) or {}
    source_url = body.get("source_url")

    if not source_url:
        logger.warning("fetch-from-source called without source_url")
        return jsonify({"error": "Provide source_url"}), 400

    logger.info("=== /fetch-from-source :: source_url=%s ===", source_url)

    links = extract_links(source_url)

    if not links:
        logger.info("No links found on %s", source_url)
        return jsonify({
            "source_url": source_url,
            "links_found": 0,
            "results": [],
        }), 200

    results = run_check(links)

    return jsonify({
        "source_url": source_url,
        "links_found": len(links),
        "results": results,
    }), 200


@app.route("/validate-non-wordpress-sites", methods=["POST"])
def validate_non_wordpress_sites():
    """Takes an array of previously-non-WordPress sites (e.g. your Failed
    tab) and re-checks each one for WordPress + recent activity. Returns
    the flat results list; n8n decides what's WordPress vs not."""
    auth_error = _check_auth()
    if auth_error:
        return auth_error

    body = request.get_json(silent=True) or {}
    websites = body.get("websites") or []

    if not websites:
        logger.warning("validate-non-wordpress-sites called without websites[]")
        return jsonify({"error": "Provide websites (array)"}), 400

    logger.info("=== /validate-non-wordpress-sites :: %d site(s) ===", len(websites))

    results = run_check(websites)

    return jsonify({
        "checked": len(websites),
        "results": results,
    }), 200


if __name__ == "__main__":
    # Local testing: `python app.py`. Railway will instead run this via
    # gunicorn (see Procfile), not this __main__ block.
    port = int(os.environ.get("PORT", 5000))
    logger.info("Starting Flask dev server on port %s", port)
    app.run(host="0.0.0.0", port=port, debug=True)