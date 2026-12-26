"""The loop that actually sends, and the four reasons it will not.

Arming has to mean something or the button is decoration, so this is the
thing the Arm button switches on. It is deliberately the dullest piece
of code here: one address at a time, a pause between each, and every
limit deferred to claim(), which was already the single place a send is
authorised. Nothing in this file decides whether a send is allowed — it
only decides whether to ask.

It will not send when:

  1. nothing is armed for that sender today — the gate, and the reason
     an unattended process cannot surprise anyone;
  2. claim() says no — outside the window, wrong weekday, cap reached,
     cooldown, suppressed, or test mode and a stranger's address;
  3. the armed list has nobody left to offer;
  4. the message will not render for that row, which stops the whole
     run rather than sending a half-merged message to the rest.

Reason 4 is a stop, not a skip, on purpose. A missing column is wrong
about the list, not about one row, and quietly sending 300 messages
saying "covering ." is worse than sending none and saying why.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime

import maildoc
import mailer
from messages import MessageError

TICK = 20.0            # seconds between passes when there is nothing to do
GAP = 8.0              # seconds between two messages from one sender


@dataclass
class Pass:
    """What one pass over one sender did, for the log and the page."""
    sender: str
    sent: int = 0
    reason: str = ""
    detail: str = ""

    def __str__(self) -> str:
        if self.sent:
            return f"{self.sender}: sent {self.sent}"
        return f"{self.sender}: {self.reason}" + (
            f" ({self.detail})" if self.detail else "")


def one_pass(ledger, post, sender: str, now: datetime,
             limit: int = 1) -> Pass:
    """Try to send up to `limit` messages for one sender. Never raises."""
    armed = ledger.armed(sender, now)
    if armed is None:
        return Pass(sender, reason="nothing armed for today")
    if armed.get("paused"):
        # Held, not cancelled. The message and the list are still there
        # and the run picks up where it stopped when it is resumed.
        return Pass(sender, reason="paused")

    doc = maildoc.Document(subject=armed["subject"], html=armed["html"])
    out = Pass(sender)
    for _ in range(max(1, limit)):
        target = ledger.next_recipient(sender, now)
        if target is None:
            out.reason = out.reason or "the armed list has nobody left"
            break

        row = dict(target["row"])
        row.setdefault("email", target["address"])
        row.setdefault("domain", target["address"].split("@")[-1])
        try:
            subject, html, text = maildoc.render(doc, row)
        except MessageError as exc:
            # Wrong about the list, not about this row. Stop.
            out.reason = "stopped: the message will not render"
            out.detail = str(exc)
            break

        # The list goes with the send, so the ledger can answer "has
        # anyone taken this address off this list" for every domain.
        result = post.send_one(
            sender, target["address"],
            mailer.Message(subject=subject, text=text, html=html), now,
            list_id=armed["list_id"])
        if result.sent:
            out.sent += 1
        else:
            out.reason = result.reason
            out.detail = result.detail
            if result.reason == mailer.PROXY_FAILED:
                # The domain's proxy would not carry it. Pausing rather
                # than just stopping this pass, because the next pass
                # would try again in a minute and keep trying all day,
                # and because the arm gate's whole promise is that a
                # run stops the moment something looks wrong. Nothing
                # is ever retried on the direct route: the address in
                # the header is the entire point of the proxy.
                try:
                    ledger.set_paused(sender, now, True)
                    out.reason = "paused: the proxy stopped working"
                except Exception as exc:                   # noqa: BLE001
                    out.detail = "%s (and pausing failed: %r)" % (
                        out.detail, exc)
            break
    return out


class Runner:
    """A daemon thread that calls one_pass for each sender, forever."""

    def __init__(self, ledger, post, senders, clock=None,
                 tick: float = TICK, gap: float = GAP):
        self._ledger = ledger
        self._post = post
        self._senders = list(senders)
        self._clock = clock or (lambda: datetime.now(ledger.tz))
        self._tick = tick
        self._gap = gap
        self._stop = threading.Event()
        self._thread = None
        self.last = {}                      # sender -> Pass, for the page

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="sender",
                                        daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def tick_once(self) -> dict:
        """One pass over every sender. Separated out so it can be tested
        without a thread, a clock or a wait."""
        now = self._clock()
        for sender in self._senders:
            try:
                self.last[sender] = one_pass(self._ledger, self._post,
                                             sender, now)
            except Exception as exc:                       # noqa: BLE001
                # A loop that dies silently is worse than one that
                # records the failure and tries again next time.
                self.last[sender] = Pass(sender, reason="error",
                                         detail=repr(exc))
        return dict(self.last)

    def _loop(self) -> None:
        while not self._stop.is_set():
            sent_any = False
            for sender in self._senders:
                if self._stop.is_set():
                    break
                try:
                    result = one_pass(self._ledger, self._post, sender,
                                      self._clock())
                except Exception as exc:                   # noqa: BLE001
                    result = Pass(sender, reason="error", detail=repr(exc))
                self.last[sender] = result
                if result.sent:
                    sent_any = True
                    self._stop.wait(self._gap)
            # A pass that sent something comes round again quickly; one
            # that found nothing waits, so an idle weekend is not a spin.
            self._stop.wait(0 if sent_any else self._tick)
