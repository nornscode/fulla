"""`draft_imessage`: the manager's only way toward an iMessage.

It sends nothing. It hands the draft to the channel as a card (see
imessage.py and confirm.py). To someone in the Mac's FULLA_IMESSAGE_ALLOW,
which the Mac announces with itself (hosts.py), the card has Send, and only
the owner's tap sends it, from the Mac. To anyone else (anyone in the owner's
Contacts, found with `mac_contacts_find`) it is a draft only: a kind with no
Send, which Fly never hands to the Mac and the Mac would refuse anyway.
"""

# Module state is set by init() before any tool runs; it is None only before then.
# pyright: reportOptionalMemberAccess=false, reportOptionalCall=false

from __future__ import annotations

from collections.abc import Callable

from fulla import imessage
from fulla.mac.tools import _normalize_handle, resolve_recipient
from fulla.tooldef import tool

_propose: Callable[[str, dict], object] | None = None
_allow: Callable[[], dict[str, str]] = dict


def init(*, propose: Callable[[str, dict], object], allow: Callable[[], dict[str, str]]):
    global _propose, _allow
    _propose = propose
    _allow = allow


def _looks_like_handle(to: str) -> bool:
    return "@" in to or sum(c.isdigit() for c in to) >= 7


@tool(side_effect=True)
def draft_imessage(to: str, text: str, why: str = "", handle: str = "") -> str:
    """Draft an iMessage to anyone in the owner's Contacts. Sends nothing. To someone the
    owner allows on the Mac, the card has Send, Edit and Cancel, and only their Send sends
    it, exactly as shown. To anyone else it is a draft only: the card has no Send, Fulla
    cannot send it, and the owner copies it to send it themselves. `to` is the person's
    name (or a handle); `handle` is their number or email, from `mac_contacts_find` when the
    Mac is connected, empty when you do not know it; `text` is the whole message as it
    should be sent; `why` is one line on why you drafted it."""
    if not text.strip():
        return "Refused: the message is empty."
    if not to.strip() and not handle.strip():
        return "Refused: say who the message is for."
    allow = _allow()
    allowed = resolve_recipient(to, allow) if to.strip() else None
    if allowed is None and handle.strip():
        allowed = resolve_recipient(handle, allow)
    if allowed is not None:
        name = next((n for n, h in allow.items() if _normalize_handle(h) == allowed), to)
        _propose(imessage.KIND, imessage.payload(name, allowed, text.strip(), why.strip()))
        return (f"Drafted for {name} ({allowed}) and shown to the owner with Send, Edit and "
                "Cancel. Nothing is sent until they choose Send; do not say it was sent.")
    # Not someone Fulla may send to: a draft only, which nothing can send.
    if not handle.strip() and _looks_like_handle(to):
        handle = to
    found = _normalize_handle(handle) if handle.strip() else ""
    name = to.strip() or found
    _propose(imessage.DRAFT_KIND, imessage.payload(name, found, text.strip(), why.strip()))
    shown = f"{name} ({found})" if found and found != name else name
    return (f"Drafted for {shown} as a draft only: the card has no Send and Fulla cannot send "
            "it; the owner copies it to send it themselves. Do not say it was sent or offer to "
            "send it.")
