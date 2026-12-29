"""Follow synthetic notifications from an Android emulator to a reconciled result.

Drives the real AndroidMessage487 collector on a running emulator and receives its
deliveries with the real webhook, SQLite storage, CSV import and reconciliation:

    uv run python examples/android-message487/emulator_lab.py --apk app-debug.apk

The collector must be a *debug* build: the released app only trusts public HTTPS
certificates, while a debug build may use HTTP to reach the machine that hosts the
emulator. The collector is reinstalled, so its previous data on the emulator is
lost. Only ``emulator-*`` serials are accepted, never a phone.

This is not evidence about Yape. ADB posts every message as ``com.android.shell``,
so the lab registers that package for its own server. The product registry must
still reject the same deliveries, and the last check proves it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from payment_reconciliation.api import WEBHOOK_TOKEN_ENV, create_app
from payment_reconciliation.domain import Provider
from payment_reconciliation.ingestion import WebhookIngestor, import_statement, validate_envelope
from payment_reconciliation.parsers import FormatVersion, ParserRegistry
from payment_reconciliation.parsers.yape import parse_yape_v1
from payment_reconciliation.reconciliation import reconcile_database
from payment_reconciliation.storage import Database, read_observations, read_webhook_stats

APP = "life.andre.message487"
LISTENER = f"{APP}/.NotificationCaptureService"
SHELL = "com.android.shell"
LETTERS = "OPERACION"  # a reference without digits, which Android 15 does not take for a code
NAVIGATION_TOP = 1850  # pixels, on the 1080x2160 screen the guide configures
LAB_REGISTRY = ParserRegistry([FormatVersion(Provider.YAPE, SHELL, "Shell", "lab", parse_yape_v1)])


class Emulator:
    """The few ADB operations the lab needs."""

    def __init__(self, serial: str) -> None:
        if not re.fullmatch(r"emulator-\d+", serial):
            raise SystemExit("Only an emulator serial such as emulator-5584 is accepted.")
        self._serial = serial

    def adb(self, *arguments: str) -> str:
        done = subprocess.run(
            ["adb", "-s", self._serial, *arguments],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        if done.returncode != 0:
            raise SystemExit(f"adb {arguments[0]} failed: {(done.stderr or done.stdout).strip()}")
        return done.stdout

    def shell(self, *words: str) -> str:
        return self.adb("shell", shlex.join(words))

    def notify(self, messages: dict[str, str]) -> None:
        """Post every message in one ADB call, so a slow computer cannot space them out."""
        post = ("cmd", "notification", "post", "-t", "Payment lab")
        self.adb("shell", "; ".join(shlex.join((*post, *item)) for item in messages.items()))

    def _screen(self) -> list[ET.Element]:
        """The visible nodes, or none while Android cannot describe a moving screen."""
        dump = "/data/local/tmp/lab.xml"
        steps = f"rm -f {dump}; uiautomator dump {dump} >/dev/null; cat {dump}; true"
        found = self.adb("shell", steps)
        try:
            return list(ET.fromstring(found).iter("node"))
        except ET.ParseError:
            return []

    def tap(self, label: str, *, scroll: bool = False) -> None:
        """Tap the element showing ``label``, scrolling down to it when asked."""
        for _ in range(15):
            for node in self._screen():
                if label not in (node.get("text"), node.get("content-desc")):
                    continue
                left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds", "")))
                if scroll and bottom > NAVIGATION_TOP:
                    continue  # half hidden: the tap would land on the navigation bar
                self.shell("input", "tap", str((left + right) // 2), str((top + bottom) // 2))
                time.sleep(1)
                return
            if scroll:
                self.shell("input", "swipe", "540", "1500", "540", "700", "300")
            time.sleep(1)
        raise SystemExit(f"The collector screen never showed {label!r}.")


class LostAnswer:
    """Let the webhook store the delivery, then answer 503 as if the reply was lost."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self.lose_next = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        lose = self.lose_next and scope["type"] == "http"
        if lose:
            self.lose_next = False

        async def answer(message: Message) -> None:
            if lose and message["type"] == "http.response.start":
                message = {**message, "status": 503}
            await send(message)

        await self._app(scope, receive, answer)


class Bodies:
    """Keep the synthetic request bodies in memory for the final control."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self.seen: list[bytes] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = bytearray()

        async def record() -> Message:
            message = await receive()
            if message["type"] == "http.request":
                body.extend(message.get("body", b""))
            return message

        await self._app(scope, record, send)
        if body:
            self.seen.append(bytes(body))


def configure(emulator: Emulator, *, port: int, token: str, skip_duplicates: bool) -> None:
    """Import the settings file through the collector's own screen, then resume."""
    settings = {
        "format": "message487-settings",
        "version": 1,
        "url": f"http://10.0.2.2:{port}/webhooks/android-message487",
        "device_code": "payment-lab",
        "auth_token": token,
        "packages": [SHELL],
        "require_ack": True,
        "notifications": True,
        "sms": False,
        "auto_select_new_apps": False,
        "sms_deduplication": True,
        "notification_deduplication": skip_duplicates,
        "deduplication_window_seconds": 1,
        "image_format": "JPEG",
        "image_quality": 80,
        "image_limits_enabled": True,
        "image_max_count": 1,
        "image_max_edge": 1024,
        "image_max_kib": 256,
        "image_total_kib": 512,
        "forward_avatars": False,
        "forward_app_icons": False,
    }
    name = f"lab-{secrets.token_hex(3)}.json"
    with tempfile.TemporaryDirectory() as directory:
        local = Path(directory) / name
        local.write_text(json.dumps(settings), encoding="utf-8")
        emulator.adb("push", str(local), f"/sdcard/Download/{name}")
    # The file picker lists a pushed file only after Android has indexed it.
    media = ("--uri", "content://media", "--method", "scan_volume", "--arg", "external_primary")
    emulator.shell("content", "call", *media)
    emulator.shell("am", "start", "-W", "-n", f"{APP}/.MainActivity")
    try:
        emulator.tap("Connection")
        emulator.tap("Import settings", scroll=True)
        emulator.tap(name)
        emulator.tap("Apply settings")
    finally:
        emulator.shell("rm", f"/sdcard/Download/{name}")  # it carries the lab token
    emulator.tap("Overview")
    emulator.tap("Resume forwarding", scroll=True)


def wait_for(condition: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.5)
    return condition()


def payment(amount: str, reference: str | None = None) -> str:
    text = f"Cliente S***o te envió un pago por S/ {amount}"
    return text if reference is None else f"{text}\nNro. de operación: {reference}"


def run(emulator: Emulator, apk: Path, port: int, directory: Path) -> bool:
    database = Database(directory / "lab.sqlite3")
    token = secrets.token_urlsafe(32)
    os.environ[WEBHOOK_TOKEN_ENV] = token
    lost_answer = LostAnswer(create_app(database, registry=LAB_REGISTRY))
    bodies = Bodies(lost_answer)
    server = uvicorn.Server(
        uvicorn.Config(bodies, host="127.0.0.1", port=port, log_level="warning")
    )
    threading.Thread(target=server.run, daemon=True).start()
    if not wait_for(lambda: server.started, 10):
        raise SystemExit(f"The lab server did not start on port {port}.")

    if f"package:{APP}\n" in emulator.adb("shell", "pm", "list", "packages").replace("\r", ""):
        emulator.adb("uninstall", APP)
    emulator.adb("install", str(apk))
    emulator.shell("cmd", "notification", "allow_listener", LISTENER)

    results: list[bool] = []

    def check(name: str, expected: object, observed: object) -> None:
        results.append(expected == observed)
        print(f"{'ok  ' if expected == observed else 'FAIL'} {name}: {observed}", flush=True)
        if expected != observed:
            print(f"     expected {expected}", flush=True)

    def counters() -> tuple[int, int]:
        stats = read_webhook_stats(database)
        return stats.accepted_count, stats.replay_count

    def post_and_count(messages: dict[str, str], *, expected: int) -> int:
        before = counters()[0]
        emulator.notify(messages)
        wait_for(lambda: counters()[0] - before >= expected, 60)
        time.sleep(3)  # leave room for a delivery that should not exist
        return counters()[0] - before

    twins = payment("25.00")
    configure(emulator, port=port, token=token, skip_duplicates=True)
    count = post_and_count({"filter-on-1": twins, "filter-on-2": twins}, expected=1)
    check("collector filter on, 2 equal payments posted, stored", 1, count)

    configure(emulator, port=port, token=token, skip_duplicates=False)
    count = post_and_count({"filter-off-1": twins, "filter-off-2": twins}, expected=2)
    check("collector filter off, 2 equal payments posted, stored", 2, count)

    accepted, replayed = counters()
    lost_answer.lose_next = True
    emulator.notify({"lost-answer": payment("40.00", LETTERS)})
    wait_for(lambda: counters()[1] > replayed, 180)
    after = counters()
    check(
        "answer lost after storing, (new deliveries, retries recognized)",
        (1, 1),
        (after[0] - accepted, after[1] - replayed),
    )

    today = datetime.now(UTC).date()
    import_statement(
        database,
        filename="lab.csv",
        raw_bytes=(
            "date,amount,currency,provider,reference\n"
            f"{today},40.00,PEN,yape,{LETTERS}\n"
        ).encode(),
    )
    classes = reconcile_database(database).counts_by_class()
    check(
        "reconciled against a statement with one row",
        {"UNAMBIGUOUS_MATCH": 1, "UNMATCHED": 3},
        {item.value: count for item, count in classes.items() if count},
    )

    count = post_and_count({"digits": payment("41.00", "12345678")}, expected=1)
    visible = "12345678" in json.loads(bodies.seen[-1])["text"]
    stored = any(item.money.amount_minor == 4100 for item in read_observations(database))
    print(f"note reference with digits: the text arrived {'complete' if visible else 'hidden'}")
    check("reference with digits, (delivered, stored as money)", (1, visible), (count, stored))

    product = Database(directory / "product.sqlite3")
    product.initialize()
    ingestor = WebhookIngestor(product)
    for body in bodies.seen:
        ingestor.ingest(validate_envelope(json.loads(body)))
    check("product registry, observations from the same bodies", 0, len(read_observations(product)))

    server.should_exit = True
    return all(results)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--apk", type=Path, required=True, help="AndroidMessage487 debug APK.")
    parser.add_argument("--serial", default="emulator-5554", help="Emulator serial.")
    parser.add_argument("--port", type=int, default=8487, help="Local port for the lab server.")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        passed = run(Emulator(options.serial), options.apk, options.port, Path(directory))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
