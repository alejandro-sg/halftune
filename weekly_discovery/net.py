"""One polite HTTP client: HTTPS only, spaced requests, retries for reads, answers cached on disk."""

import concurrent.futures
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "halftune/0.1 (open source, personal use)"
CACHE_DAYS = 30


class NetError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the Authorization header to another host."""

    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def request(url, body=None, headers=None, tries=4):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and parts.hostname != "127.0.0.1":
        raise NetError(f"Refusing to use an address without HTTPS: {parts.hostname}")
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(tries):
        wait = None
        req = urllib.request.Request(url, data, {"User-Agent": USER_AGENT, "Accept": "application/json",
                                                 "Content-Type": "application/json", **(headers or {})})
        try:
            with _opener.open(req, timeout=60) as response:
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            code = error.code
            retry_after = error.headers.get("Retry-After") if error.headers else None
            error.close()
            problem = NetError(f"{parts.hostname} answered {code}", code)
            if code != 429 and code < 500:
                raise problem from None
            if code == 429 and retry_after and retry_after.strip().isdigit():
                wait = min(int(retry_after.strip()), 15)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            problem = NetError(f"Could not reach {parts.hostname}: {getattr(error, 'reason', error)}")
        except ValueError:
            problem = NetError(f"{parts.hostname} sent an answer that isn't JSON")
        if attempt + 1 < tries:
            time.sleep(wait if wait is not None else 2 ** (attempt + 1))
    raise problem from None


class Cache:
    """Remembers answers for 30 days, so a rebuild in the same week gives the same list and few requests."""

    def __init__(self, path: Path, interval=1.05, at_once=3):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)  # callers take turns
        self.db.execute("pragma journal_mode=WAL")
        self.db.execute("create table if not exists answers (request text primary key, answer text, saved real)")
        self.interval, self.at_once, self.last = interval, at_once, 0.0

    def get_many(self, name, items, fetch, batch):
        """Answers for each item. Asks only for the missing ones; fetch(batch) returns {item: answer}."""
        found = self.known(name, items)
        missing = [item for item in sorted(items) if item not in found]
        parts = [missing[start:start + batch] for start in range(0, len(missing), batch)]
        # The limit is on how often a request may start, so slow answers can overlap.
        with concurrent.futures.ThreadPoolExecutor(self.at_once) as pool:
            waiting, problem = {}, None
            while (parts and not problem) or waiting:
                if parts and not problem and len(waiting) < self.at_once:
                    time.sleep(max(0, self.last + self.interval - time.monotonic()))
                    self.last = time.monotonic()
                    part = parts.pop(0)
                    waiting[pool.submit(fetch, part)] = part
                    if parts and len(waiting) < self.at_once:
                        continue
                for done in concurrent.futures.wait(waiting, return_when=concurrent.futures.FIRST_COMPLETED).done:
                    part = waiting.pop(done)
                    if done.exception():
                        problem = problem or done.exception()
                    else:
                        self.save(name, part, done.result())
                        found.update({item: done.result().get(item) for item in part})
        if problem:
            raise problem
        return found

    def known(self, name, items):
        """The answers that are already saved, without asking for the others."""
        found, oldest = {}, time.time() - CACHE_DAYS * 86400
        keys = {json.dumps([name, item]): item for item in sorted(items)}
        key_list = list(keys)
        for start in range(0, len(key_list), 500):
            chunk = key_list[start:start + 500]
            marks = ",".join("?" * len(chunk))
            rows = self.db.execute(
                f"select request, answer from answers where request in ({marks}) and saved > ?",
                (*chunk, oldest),
            ).fetchall()
            for req_key, answer in rows:
                found[keys[req_key]] = json.loads(answer)
        return found

    def save(self, name, items, answers):
        self.db.executemany("insert or replace into answers values (?, ?, ?)", [
            (json.dumps([name, item]), json.dumps(answers.get(item)), time.time()) for item in items])
        self.db.commit()
