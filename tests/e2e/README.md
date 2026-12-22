# Phase 17 E2E Scenario Harness

This directory exercises the real assistant stack (`AssistantHub` + `AssistantBrain` + `ToolRegistry` + `SafetyGate` + `TaskManager` + `TaskCheckpointStore` + `Observation` + `ActionVerifier` + `AppAdapterRegistry` + overlay) without network, microphone, or a live display.

## How to add a scenario

1. Create `tests/e2e/test_s<N>_<name>.py` using `AssistantE2EHarness` from `tests.e2e.harness`.
2. Mutate initial state via `harness.desktop` (`set_window`, `files`, `processes`, `ocr_blocks`).
3. Queue scripted planner responses via `harness.provider.queue_tool_call(...)` / `queue_done(...)` (or use Tier-0/1 instant/local paths).
4. Enter through the real hub API (`harness.run_task(...)`, `hub.handle_envelope(...)` for `ai.task.steer` / `ai.task.resume`, `hub.stop_all(...)`, or `tools.invoke(...)`).
5. Assert on `harness.client.envelopes`, `harness.hub.task_manager`, `harness.desktop`, `harness.overlay`, and audit logs.
6. Register the new module in `tests/run_regression.py`.

## Reminder
Passing fake E2E scenarios does **not** count as live acceptance. User-visible behaviour must also be proven live on the owner's PC/phone with screenshots/logs/timestamps.
