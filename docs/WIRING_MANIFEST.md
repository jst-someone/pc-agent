# Phase 17 Wiring Manifest

Every symbol listed below must have at least one **non-test caller** outside its own defining module.
Enforced by `tools/dead_code_check.py`.

## Part A — PC (`--part A`)

- `pc:TaskManager` | `assistant/task_manager.py` | Instantiated in `AssistantHub.__init__`, driven by `AssistantBrain.run_task`
- `pc:TaskCheckpointStore` | `assistant/task_manager.py` | Instantiated in `AssistantHub.__init__`, persists redacted step checkpoints
- `pc:Observation` | `assistant/pc/observation.py` | Built on every observe step in `brain.py` / `pc_node.py`
- `pc:build_observation` | `assistant/pc/observation.py` | Called from observe path in `brain.py` / `pc_node.py`
- `pc:CoordinateMapper` | `assistant/pc/coords.py` | Used by `Observation` / click target resolution in `pc_node.py` / `locator.py`
- `pc:WindowsMediaOcrEngine` | `assistant/pc/ocr.py` | Instantiated/wired into visual observe fallback & verifier
- `pc:ActionVerifier` | `assistant/pc/verifier.py` | Called after state-changing actions in `brain.py`
- `pc:ElementLocator` | `assistant/pc/locator.py` | Used by `annotations.py` and `brain.py` / `pc_node.py`
- `pc:classify_modal` | `assistant/pc/locator.py` | Called during observe/recovery in `brain.py`
- `pc:annotate` | `assistant/pc/annotations.py` | Exposed as planner meta-tool and "where is X" handler
- `pc:cursor` | `assistant/pc/overlay.py` | Called on drive-mode cursor glides / annotations
- `pc:move_cursor_smooth` | `assistant/pc/overlay.py` | Called before drive-mode clicks using `cursor_speed`
- `pc:show_stop_pill` | `assistant/pc/overlay.py` | Shown while any task runs; wired to `hub.stop_all`
- `pc:is_steering_phrase` | `assistant/instant.py` | Called in `agent.py` transcript/quick-bar routing
- `pc:format_user_correction` | `assistant/instant.py` | Called in `hub._handle_task_steer`
- `pc:build_default_adapter_registry` | `assistant/pc/adapters/__init__.py` | Called in `assistant/tools.py` to expose adapter tools
- `pc:NotepadAdapter` | `assistant/pc/adapters/notepad_explorer.py` | Registered in `build_default_adapter_registry` and wired via `ToolRegistry`
- `pc:FileExplorerAdapter` | `assistant/pc/adapters/notepad_explorer.py` | Registered in `build_default_adapter_registry` and wired via `ToolRegistry`
- `pc:WindowsSettingsAdapter` | `assistant/pc/adapters/settings.py` | Registered in `build_default_adapter_registry` and wired via `ToolRegistry`
- `pc:VSCodeAdapter` | `assistant/pc/adapters/vscode.py` | Registered in `build_default_adapter_registry` and wired via `ToolRegistry`
- `pc:BrowserAdapter` | `assistant/pc/adapters/browser.py` | Registered in `build_default_adapter_registry` and wired via `ToolRegistry`
- `pc:cursor_speed` | `assistant/config.py` | Passed from config/UI into `move_cursor_smooth` in live drive path

## Part B — Android (`--part all`)

- `android:TaskLifecycleRecord` | `app/src/main/java/com/example/remotepc/assistant/TaskLifecycle.kt` | Used in `PhoneStandaloneAgent`
- `android:AndroidAdapterExecutor` | `app/src/main/java/com/example/remotepc/assistant/AndroidAppAdapters.kt` | Used in `PhoneStandaloneAgent`
- `android:VisualObservationEngine` | `app/src/main/java/com/example/remotepc/assistant/VisualObservation.kt` | Used in `PhoneStandaloneAgent`
- `android:AssistantSession` | `app/src/main/java/com/example/remotepc/assistant/AssistantSession.kt` | Used in `PhoneStandaloneAgent` & `VoiceCapturePipeline`
- `android:steerTaskAsync` | `app/src/main/java/com/example/remotepc/assistant/PhoneStandaloneAgent.kt` | Called in `AssistantTabController`
- `android:AndroidOverlayController` | `app/src/main/java/com/example/remotepc/assistant/AndroidOverlayController.kt` | Used in `PhoneStandaloneAgent` / accessibility service
