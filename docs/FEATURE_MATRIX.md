# Feature Matrix — PC `ToolRegistry` & Android `AndroidToolHandler`

Generated automatically by `tools/generate_feature_matrix.py` (69 PC tools + 11 Android tools).

## PC Tools (`ToolRegistry` + Phase 9 Adapters)

| Tool | Risk | Permission | Nodes | Unit Test | Voice | Typed | UI Feedback | Paired/Unpaired/Offline |
|---|---|---|---|---|---|---|---|---|
| `adapter.browser.navigate` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.browser.open` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.browser.read_page` | `R0` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.file_explorer.delete` | `R3` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.file_explorer.list` | `R0` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.file_explorer.mkdir` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.file_explorer.open` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.file_explorer.rename` | `R2` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.generic_uia.click_element` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.generic_uia.inspect` | `R0` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.generic_uia.set_text` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.generic_vision.click_visual` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.generic_vision.open` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.generic_vision.type_visual` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.notepad.open` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.notepad.read_text` | `R0` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.notepad.write_text` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.vscode.command_palette` | `R2` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.vscode.open` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.vscode.open_file` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.vscode.run_terminal` | `R3` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.windows_settings.open` | `R1` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `adapter.windows_settings.toggle_setting` | `R2` | `ai_control` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `app_action` | `R1` | `input` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `app_list` | `R0` | `system_info` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `battery` | `R0` | `system_info` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `call_action` | `R2` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `call_dial` | `R2` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `clipboard_get` | `R1` | `clipboard` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `clipboard_set` | `R1` | `clipboard` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `create_calendar_event` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `disk_info` | `R0` | `system_info` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `file_copy` | `R1` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `file_delete` | `R2` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `file_meta` | `R0` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `file_move` | `R1` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `file_read_text` | `R0` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `file_rename` | `R1` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `find_phone` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `get_stats` | `R0` | `system_info` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `kill_process` | `R2` | `power` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `launch_app` | `R1` | `input` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `list_apps` | `R1` | `input` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `list_dir` | `R0` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `list_processes` | `R0` | `system_info` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `media_key` | `R1` | `audio` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `mkdir` | `R1` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `mute` | `R1` | `audio` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `open_url` | `R1` | `input` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `phone_launch_app` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `phone_notifications_read` | `R0` | `system_info` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `phone_open_url` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `phone_set_volume` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `photo_send` | `R1` | `files` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `photos_recent` | `R1` | `files` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `power` | `R2` | `power` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `run_terminal` | `R3` | `terminal` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `schedule_power` | `R2` | `power` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `screenshot` | `R0` | `view_screen` | `pc/android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `search_files` | `R0` | `files` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `send_file_to_device` | `R1` | `files` | `pc/android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `set_alarm_or_timer` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `set_dnd` | `R1` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `sms_send` | `R2` | `input` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `sms_thread` | `R0` | `system_info` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `sms_threads` | `R0` | `system_info` | `android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `ui_act` | `R1` | `input` | `pc/android` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `volume_get` | `R1` | `audio` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |
| `volume_set` | `R1` | `audio` | `pc` | yes | yes | yes | status + audit | PC local (remote needs `ai_control`) |

## Android Tools (`AndroidToolHandler` & Phone Link)

| Tool | Risk | Permission | Unit Test | Voice | Typed | UI Feedback | Paired/Unpaired/Offline |
|---|---|---|---|---|---|---|---|
| `phone_launch_app` | `R1` | `none` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
| `phone_open_url` | `R1` | `none` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
| `phone_set_volume` | `R1` | `none` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
| `phone_notifications_read` | `R1` | `notification_listener` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
| `set_alarm_or_timer` | `R1` | `alarm_clock` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
| `create_calendar_event` | `R2` | `calendar_intent` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
| `sms_list / sms_send` | `R3 (send)` | `sms` | yes | yes | yes | dialog/banner | paired/unpaired (offline msg) |
| `call_place` | `R3` | `phone_call` | yes | yes | yes | dialog/banner | paired/unpaired (offline msg) |
| `photos_browse` | `R1` | `media_read` | yes | yes | yes | dialog/banner | paired/unpaired (offline msg) |
| `find_phone` | `R1` | `none` | yes | yes | yes | dialog/banner | paired/offline |
| `set_dnd` | `R2` | `notification_policy` | yes | yes | yes | dialog/banner | paired/unpaired/offline |
