"""Phase 8.5: Element locator fallback ladder, modal classification, and recovery."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from assistant.pc.coords import uia_rect_center
from assistant.pc.observation import Observation

LocatorStrategy = Literal["automation_id", "name_role", "ocr_text", "visual", "ask_user"]
ModalClass = Literal["none", "benign_dismiss", "ask_user"]


@dataclass(frozen=True)
class ElementQuery:
    """Descriptor for finding a UI target across the fallback ladder."""

    automation_id: str = ""
    name: str = ""
    role: str = ""
    ocr_text: str = ""
    visual_hint: str = ""


@dataclass(frozen=True)
class LocatedTarget:
    """Result of resolving an ElementQuery against an Observation."""

    found: bool
    strategy: LocatorStrategy
    center: tuple[int, int] | None = None
    rect: tuple[int, int, int, int] | None = None
    element_n: int | None = None
    label: str = ""
    detail: str = ""


@dataclass(frozen=True)
class ModalDecision:
    """Classification of an unexpected modal dialog."""

    classification: ModalClass
    dismiss_button_n: int | None = None
    reason: str = ""

    @property
    def is_modal(self) -> bool:
        return self.classification != "none"

    @property
    def kind(self) -> str:
        return str(self.classification)


_BENIGN_DISMISS_LABELS = ("ok", "close", "dismiss", "not now", "remind me later", "skip", "later", "got it")
_RISKY_MODAL_WORDS = (
    "delete",
    "remove",
    "format",
    "pay",
    "purchase",
    "billing",
    "sign out",
    "overwrite",
    "uninstall",
    "administrator",
    "permission",
    "security",
)


def classify_modal(obs: Observation) -> ModalDecision:
    """Classifies an unexpected dialog as `benign_dismiss` vs `ask_user`."""
    title_low = (obs.window_title or "").lower()
    all_text = " ".join([title_low] + [e.name.lower() for e in obs.elements] + [b.text.lower() for b in obs.ocr_blocks])

    is_modal_hint = any(
        w in title_low for w in ("update", "notice", "welcome", "dialog", "tip", "alert", "confirm", "release notes")
    )
    if not is_modal_hint:
        return ModalDecision(classification="none", reason="not a modal dialog")

    if any(risk in all_text for risk in _RISKY_MODAL_WORDS):
        return ModalDecision(classification="ask_user", reason="modal contains consequential keywords")

    for el in obs.elements:
        if el.role.lower() == "button" and el.enabled:
            el_low = el.name.strip().lower()
            if any(lbl == el_low or el_low.startswith(lbl) for lbl in _BENIGN_DISMISS_LABELS):
                return ModalDecision(
                    classification="benign_dismiss",
                    dismiss_button_n=el.n,
                    reason=f"benign dismiss button '{el.name}'",
                )
    return ModalDecision(classification="ask_user", reason="modal has no safe dismiss button")


class ElementLocator:
    """Locates targets in order: automation_id → name/role → ocr_text → visual → ask_user."""

    def __init__(
        self,
        *,
        visual_locator_fn: Callable[[Observation, ElementQuery], tuple[int, int, int, int] | None] | None = None,
    ) -> None:
        self._visual_locator_fn = visual_locator_fn

    def locate(self, obs: Observation, query: ElementQuery) -> LocatedTarget:
        # 1. Exact automation_id
        if query.automation_id:
            target_id = query.automation_id.strip().lower()
            for el in obs.elements:
                if el.automation_id and el.automation_id.strip().lower() == target_id:
                    return LocatedTarget(
                        found=True,
                        strategy="automation_id",
                        center=el.center,
                        rect=el.rect,
                        element_n=el.n,
                        label=el.name,
                        detail=f"matched automation_id '{el.automation_id}'",
                    )

        # 2. Name / role match
        if query.name:
            name_low = query.name.strip().lower()
            role_low = query.role.strip().lower()
            for el in obs.elements:
                role_ok = (not role_low) or (el.role.strip().lower() == role_low)
                if role_ok and name_low in el.name.lower():
                    return LocatedTarget(
                        found=True,
                        strategy="name_role",
                        center=el.center,
                        rect=el.rect,
                        element_n=el.n,
                        label=el.name,
                        detail=f"matched name/role '{el.role}:{el.name}'",
                    )

        # 3. OCR text match
        ocr_needle = (query.ocr_text or query.name).strip().lower()
        if ocr_needle and obs.ocr_blocks:
            for blk in obs.ocr_blocks:
                if ocr_needle in blk.text.lower():
                    return LocatedTarget(
                        found=True,
                        strategy="ocr_text",
                        center=uia_rect_center(blk.rect),
                        rect=blk.rect,
                        element_n=None,
                        label=blk.text,
                        detail=f"matched OCR text '{blk.text[:60]}'",
                    )

        # 4. Visual model fallback
        if self._visual_locator_fn is not None and (query.visual_hint or query.name):
            rect = self._visual_locator_fn(obs, query)
            if rect is not None:
                return LocatedTarget(
                    found=True,
                    strategy="visual",
                    center=uia_rect_center(rect),
                    rect=rect,
                    element_n=None,
                    label=query.visual_hint or query.name,
                    detail="matched via visual model fallback",
                )

        # 5. Ask user
        return LocatedTarget(
            found=False,
            strategy="ask_user",
            detail=f"could not locate target '{query.automation_id or query.name or query.ocr_text}'",
        )

    def locate_with_recovery(
        self,
        observe_fn: Callable[[], Observation],
        query: ElementQuery,
        *,
        scroll_fn: Callable[[], bool] | None = None,
        max_scrolls: int = 2,
        alt_queries: tuple[ElementQuery, ...] = (),
        expected_window: str = "",
        refocus_fn: Callable[[str], bool] | None = None,
    ) -> tuple[LocatedTarget, list[str]]:
        """Attempts re-observe, wrong-window refocus, scroll, and alternate locators before ask_user."""
        log: list[str] = []
        obs = observe_fn()

        if expected_window and expected_window.lower() not in (obs.window_title or "").lower():
            if refocus_fn is not None and refocus_fn(expected_window):
                log.append(f"refocused:{expected_window}")
                obs = observe_fn()

        target = self.locate(obs, query)
        if target.found:
            log.append(f"found:{target.strategy}")
            return target, log

        # Re-observe once in case UI was still rendering
        log.append("reobserve")
        obs = observe_fn()
        target = self.locate(obs, query)
        if target.found:
            log.append(f"found_after_reobserve:{target.strategy}")
            return target, log

        # Scroll attempts
        if scroll_fn is not None:
            for idx in range(max(0, max_scrolls)):
                if not scroll_fn():
                    break
                log.append(f"scroll:{idx + 1}")
                obs = observe_fn()
                target = self.locate(obs, query)
                if target.found:
                    log.append(f"found_after_scroll:{target.strategy}")
                    return target, log

        # Alternate locators
        for alt in alt_queries:
            log.append(f"alt:{alt.automation_id or alt.name or alt.ocr_text}")
            target = self.locate(obs, alt)
            if target.found:
                log.append(f"found_alt:{target.strategy}")
                return target, log

        log.append("ask_user")
        return target, log
