"""Every limit and timing the spec names, in one place."""

from datetime import timedelta

SITE_CONCURRENCY = 3
DOWNLOAD_CONCURRENCY = 3
RETRY_ATTEMPTS = 3
RETRY_BASE_SECONDS = 2.0
MAX_RETRY_DELAY_SECONDS = 60.0  # a server's Retry-After never stalls a run longer than this
CHUNK_BYTES = 64 * 1024
HTTP_TIMEOUT_SECONDS = 30.0
CATALOG_MAX_AGE = timedelta(hours=12)
API_PAGE_SIZE = 100
# An ordinary browser agent: some hosts (e.g. audio.buzzsprout.com behind Cloudflare) reject
# identifying crawler agents. It names no browser version on purpose: on 2026-12-28 Buzzsprout
# returned 403 for a full but outdated Chrome/124 string while accepting this one, so a pinned
# version would go stale and start failing again.
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

# Wayback Machine (spec section 5.4). Save Page Now's limits change, so each is a constant.
# CDX lookups were seen taking over a minute on 2026-10-02, hence the longer timeout.
WAYBACK_TIMEOUT_SECONDS = 120.0
ARCHIVE_CONCURRENCY = 3  # capture jobs at once; the slot check keeps it within `available`
SUBMITS_PER_MINUTE_WITH_KEYS = 6  # SPN2 allows 7
SUBMITS_PER_MINUTE_ANONYMOUS = 2  # SPN2 allows 3
SLOT_WAIT_SECONDS = 30.0  # E33: wait this long before asking for a free slot again
CAPTURE_POLL_SECONDS = 10.0  # between job-status checks
CAPTURE_PENDING_TIMEOUT = timedelta(minutes=15)  # E26
TARGET_RATE_LIMIT_WAIT_SECONDS = 20.0  # E34
# E33: how many times one URL is resubmitted after "user-session-limit" before the capture
# fails. Each resubmission already waits for a free slot, so this only ends a livelock where
# the slot check keeps passing (or failing) while SPN2 keeps refusing.
SESSION_LIMIT_MAX_RESUBMITS = 10
