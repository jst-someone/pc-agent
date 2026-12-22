"""Wake-engine tuning presets.

`legacy`  reproduces the original behaviour exactly (kept for A/B comparison and the old tests).
`strict`  is the new default: one recognition attempt per complete utterance, a competing dictation
          grammar so ordinary speech is absorbed instead of force-fitted onto the wake phrase,
          no loose phrase fragments, and the voiceprint demoted from "bypass" to optional veto.
`commands` is `strict` plus one attempt when a long utterance overflows, so "Hey Onyx open Chrome"
          said in one breath can still wake (costs extra false-accept risk; measure before using).

Every number below is a starting point that must be confirmed with tools/wake_eval.py (sweep) and
tools/wake_soak.py on the target machine; none of the recognizer-side numbers could be verified on
the machine this code was written on (no Windows speech recognizer available).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from assistant.voice.wake_gate import GateConfig, SegmenterConfig

VOICEPRINT_MODES = ("off", "veto", "bypass")


@dataclass(frozen=True)
class WakeTuning:
    name: str = "strict"

    # --- segmentation (what the recogniser is allowed to see) ---
    prefix_marks: tuple[int, ...] = ()
    end_quiet_chunks: int = 2
    overflow_attempt: bool = False
    adapt_noise_on_runaway: bool = True  # legacy: False
    gate: GateConfig = field(
        default_factory=lambda: GateConfig(
            enabled=True,
            # Calibrated on the owner's clips (dev split, anti-aliased 16 kHz): keeps 98-100% of positives
            # while removing blips/clicks. Crest/ZCR rules are disabled: their separation in that dataset
            # came from recording-chain differences (48 kHz stereo vs 16 kHz mono), not from the speech.
            min_duration_s=0.20,
            max_duration_s=1.55,
            min_voiced_ratio=0.30,
            max_crest=99.0,
            max_zcr=1.0,
            min_peak_rms=200.0,
            max_bursts=5,
        )
    )

    # --- recogniser ---
    competing_grammar: bool = True
    wildcard_grammar: bool = False  # "<phrase> ..." grammar: a second false-accept channel
    allow_bare_name: bool = False  # bare "onyx" without "hey"
    loose_variants: bool = False  # "on x", "a onyx", "oh nix", "hi onyx", "ok onyx" ...
    confidence_base: float = 0.72  # min_conf = clamp(base - slope * sensitivity)
    confidence_slope: float = 0.30
    confidence_min: float = 0.40
    confidence_max: float = 0.85
    reject_threshold: int = 50  # SAPI CFGConfidenceRejectionThreshold (0-100)
    dictation_min_confidence: float = 0.45  # when the dictation grammar literally heard the phrase

    # --- voiceprint ---
    voiceprint_mode: str = "off"  # off | veto | bypass
    voiceprint_min_samples: int = 3
    voiceprint_veto_margin: float = 0.12  # veto if similarity < store.threshold - margin

    # --- misc ---
    cooldown_s: float = 2.0

    # ------------------------------------------------------------------ derived helpers
    def min_confidence(self, sensitivity: float) -> float:
        s = max(0.05, min(0.99, float(sensitivity)))
        return max(self.confidence_min, min(self.confidence_max, self.confidence_base - self.confidence_slope * s))

    def segmenter_config(self) -> SegmenterConfig:
        return SegmenterConfig(
            prefix_marks=tuple(self.prefix_marks),
            end_quiet_chunks=int(self.end_quiet_chunks),
            overflow_attempt=bool(self.overflow_attempt),
            adapt_noise_on_runaway=bool(self.adapt_noise_on_runaway),
        )

    def describe(self, sensitivity: float | None = None) -> dict[str, Any]:
        d: dict[str, Any] = {
            "profile": self.name,
            "prefix_marks": list(self.prefix_marks),
            "end_quiet_chunks": self.end_quiet_chunks,
            "overflow_attempt": self.overflow_attempt,
            "adapt_noise_on_runaway": self.adapt_noise_on_runaway,
            "gate_enabled": self.gate.enabled,
            "gate_duration_s": [self.gate.min_duration_s, self.gate.max_duration_s],
            "competing_grammar": self.competing_grammar,
            "wildcard_grammar": self.wildcard_grammar,
            "allow_bare_name": self.allow_bare_name,
            "loose_variants": self.loose_variants,
            "reject_threshold": self.reject_threshold,
            "voiceprint_mode": self.voiceprint_mode,
            "cooldown_s": self.cooldown_s,
        }
        if sensitivity is not None:
            d["sensitivity"] = round(float(sensitivity), 3)
            d["min_confidence"] = round(self.min_confidence(sensitivity), 3)
        return d

    def with_overrides(self, **kw: Any) -> "WakeTuning":
        return replace(self, **kw)

    # ------------------------------------------------------------------ presets
    @staticmethod
    def legacy() -> "WakeTuning":
        """Exactly the pre-Phase-3-fix behaviour."""
        return WakeTuning(
            name="legacy",
            prefix_marks=(5, 9, 13, 17),
            end_quiet_chunks=2,
            overflow_attempt=False,
            adapt_noise_on_runaway=False,
            gate=GateConfig.disabled(),
            competing_grammar=False,
            wildcard_grammar=True,
            allow_bare_name=True,
            loose_variants=True,
            confidence_base=0.56,
            confidence_slope=0.24,
            confidence_min=0.36,
            confidence_max=0.70,
            reject_threshold=35,
            dictation_min_confidence=0.0,
            voiceprint_mode="bypass",
            voiceprint_min_samples=1,
            cooldown_s=2.0,
        )

    @staticmethod
    def strict() -> "WakeTuning":
        return WakeTuning(name="strict")

    @staticmethod
    def commands() -> "WakeTuning":
        return WakeTuning(name="commands", overflow_attempt=True)

    @staticmethod
    def by_name(name: str | None) -> "WakeTuning":
        key = str(name or "strict").strip().lower()
        if key == "legacy":
            return WakeTuning.legacy()
        if key == "commands":
            return WakeTuning.commands()
        if key in ("strict", "default", ""):
            return WakeTuning.strict()
        raise ValueError(f"Unknown wake profile {name!r} (expected legacy|strict|commands)")

    @staticmethod
    def from_settings(profile: str | None, voiceprint_mode: str | None = None) -> "WakeTuning":
        t = WakeTuning.by_name(profile)
        vm = str(voiceprint_mode or "").strip().lower()
        if vm in VOICEPRINT_MODES and vm != t.voiceprint_mode:
            t = t.with_overrides(voiceprint_mode=vm)
        return t
