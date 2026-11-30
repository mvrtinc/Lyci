//! Tauri-оболочка Lyci.
//!
//! Оболочка не содержит бизнес-логики: она запускает единый Python-backend
//! (`lyci_assistant/server.py`), ждёт `runtime.json` и открывает окно на
//! локальный адрес backend-а. Backend сам раздаёт собранный UI и вшивает
//! runtime-токен, поэтому окно и API живут на одном origin.

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::Value;
use tauri::menu::{CheckMenuItem, CheckMenuItemBuilder, MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

#[cfg(target_os = "windows")]
mod single_instance;

/// Backend, запущенный этой оболочкой (чтобы погасить его при выходе).
static BACKEND: Mutex<Option<Child>> = Mutex::new(None);

/// Включён ли сквозной режим окна персонажа.
static CLICK_THROUGH: AtomicBool = AtomicBool::new(false);

/// Пункт меню трея «Сквозной режим» — чтобы отражать текущее состояние.
static THROUGH_ITEM: Mutex<Option<CheckMenuItem<tauri::Wry>>> = Mutex::new(None);

/// Предупреждение стартового экрана (например, занятый Ctrl+Alt+L),
/// которое UI покажет тостом, когда будет готов.
static STARTUP_NOTICE: Mutex<Option<String>> = Mutex::new(None);

const DEFAULT_PORT: u16 = 8765;

fn runtime_file() -> PathBuf {
    if let Ok(path) = std::env::var("LYCI_RUNTIME_FILE") {
        if !path.trim().is_empty() {
            return PathBuf::from(path);
        }
    }
    let base = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| {
        let home = std::env::var("USERPROFILE").unwrap_or_else(|_| ".".into());
        format!("{home}\\AppData\\Local")
    });
    PathBuf::from(base).join("Lyci").join("runtime.json")
}

fn read_runtime() -> Option<Value> {
    let mut raw = String::new();
    std::fs::File::open(runtime_file())
        .ok()?
        .read_to_string(&mut raw)
        .ok()?;
    serde_json::from_str(&raw).ok()
}

fn port_open(port: u16) -> bool {
    let address = format!("127.0.0.1:{port}");
    let Ok(mut addrs) = address.to_socket_addrs() else {
        return false;
    };
    let Some(addr) = addrs.next() else {
        return false;
    };
    TcpStream::connect_timeout(&addr, Duration::from_millis(320)).is_ok()
}

fn backend_healthy(port: u16, pid: u64) -> bool {
    let address = ([127, 0, 0, 1], port).into();
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_millis(320)) else {
        return false;
    };
    let timeout = Some(Duration::from_millis(900));
    let _ = stream.set_read_timeout(timeout);
    let _ = stream.set_write_timeout(timeout);
    let request =
        format!("GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut response = String::new();
    if stream.take(65536).read_to_string(&mut response).is_err() {
        return false;
    }
    let Some((headers, body)) = response.split_once("\r\n\r\n") else {
        return false;
    };
    if !headers
        .lines()
        .next()
        .is_some_and(|line| line.starts_with("HTTP/1.0 200 ") || line.starts_with("HTTP/1.1 200 "))
    {
        return false;
    }
    let Ok(health) = serde_json::from_str::<Value>(body) else {
        return false;
    };
    health.get("ok").and_then(Value::as_bool) == Some(true)
        && health.get("assistant").and_then(Value::as_str) == Some("Lyci")
        && health.get("pid").and_then(Value::as_u64) == Some(pid)
}

fn project_root() -> PathBuf {
    // .../ui/src-tauri -> .../ui -> корень проекта
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest
        .parent()
        .and_then(|ui| ui.parent())
        .map(PathBuf::from)
        .unwrap_or(manifest)
}

/// Найти backend: сначала sidecar рядом с ресурсами, затем локальный проект
/// (режим разработки или установка «alfa», где Python-часть лежит рядом).
fn backend_command(app: &tauri::AppHandle) -> Option<Command> {
    let resource_dir = app.path().resource_dir().ok();
    if let Some(dir) = resource_dir.as_ref() {
        let exe = dir.join("backend").join("lyci-server.exe");
        if exe.exists() {
            let mut command = Command::new(exe);
            command.current_dir(dir.join("backend"));
            return Some(command);
        }
        let script = dir.join("backend").join("lyci_assistant").join("server.py");
        if script.exists() {
            let mut command = Command::new("python");
            command
                .arg(&script)
                .arg("--port")
                .arg(DEFAULT_PORT.to_string())
                .current_dir(dir.join("backend"));
            return Some(command);
        }
    }

    let mut roots: Vec<PathBuf> = Vec::new();
    if let Ok(explicit) = std::env::var("LYCI_PROJECT_ROOT") {
        if !explicit.trim().is_empty() {
            roots.push(PathBuf::from(explicit));
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            roots.push(dir.to_path_buf());
            if let Some(parent) = dir.parent() {
                roots.push(parent.to_path_buf());
            }
        }
    }
    roots.push(project_root());

    for root in roots {
        let script = root.join("lyci_assistant").join("server.py");
        if script.exists() {
            let mut command = Command::new("python");
            command
                .arg(&script)
                .arg("--port")
                .arg(DEFAULT_PORT.to_string())
                .current_dir(&root);
            return Some(command);
        }
    }
    None
}

fn start_backend(app: &tauri::AppHandle) {
    let Some(mut command) = backend_command(app) else {
        eprintln!("Lyci: backend не найден");
        return;
    };

    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    match command.spawn() {
        Ok(child) => {
            if let Ok(mut guard) = BACKEND.lock() {
                *guard = Some(child);
            }
            println!("Lyci: backend запущен");
        }
        Err(error) => eprintln!("Lyci: не удалось запустить backend: {error}"),
    }
}

fn stop_backend() {
    if let Ok(mut guard) = BACKEND.lock() {
        if let Some(mut child) = guard.take() {
            if request_backend_shutdown(child.id()) {
                let deadline = Instant::now() + Duration::from_secs(15);
                while Instant::now() < deadline {
                    if let Ok(Some(_)) = child.try_wait() {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn request_backend_shutdown(pid: u32) -> bool {
    let Some(runtime) = read_runtime() else {
        return false;
    };
    if runtime.get("pid").and_then(Value::as_u64) != Some(u64::from(pid)) {
        return false;
    }
    let Some(port) = runtime
        .get("port")
        .and_then(Value::as_u64)
        .and_then(|port| u16::try_from(port).ok())
    else {
        return false;
    };
    let Some(token) = runtime.get("token").and_then(Value::as_str) else {
        return false;
    };
    if token.is_empty() || token.contains(['\r', '\n']) {
        return false;
    }
    let address = ([127, 0, 0, 1], port).into();
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_millis(500)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
    let request = format!("POST /api/shutdown HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nX-Lyci-Token: {token}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut response = String::new();
    if stream.take(65536).read_to_string(&mut response).is_err() {
        return false;
    }
    response.starts_with("HTTP/1.0 200 ") || response.starts_with("HTTP/1.1 200 ")
}

fn dev_server_up() -> bool {
    port_open(1420)
}

fn wait_for_backend(timeout: Duration) -> Option<String> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(runtime) = read_runtime() {
            if let (Some(port), Some(pid)) = (
                runtime
                    .get("port")
                    .and_then(Value::as_u64)
                    .and_then(|port| u16::try_from(port).ok()),
                runtime.get("pid").and_then(Value::as_u64),
            ) {
                if backend_healthy(port, pid) {
                    return Some(format!("http://127.0.0.1:{port}/"));
                }
            }
        }
        if Instant::now() >= deadline {
            return None;
        }
        std::thread::sleep(Duration::from_millis(400));
    }
}

fn resolve_url(app: &tauri::AppHandle) -> String {
    if let Ok(explicit) = std::env::var("LYCI_UI_URL") {
        if !explicit.trim().is_empty() {
            return explicit;
        }
    }

    // В dev-режиме предпочитаем Vite (HMR), иначе — раздачу самого backend-а.
    if cfg!(debug_assertions) && dev_server_up() {
        if wait_for_backend(Duration::from_secs(1)).is_none() {
            start_backend(app);
        }
        return "http://localhost:1420/".to_string();
    }

    if let Some(url) = wait_for_backend(Duration::from_secs(1)) {
        return url;
    }

    start_backend(app);
    if let Some(url) = wait_for_backend(Duration::from_secs(75)) {
        return url;
    }

    // Backend не ответил — показываем локальную страницу с объяснением.
    "data:text/html;charset=utf-8,\
     %3Cbody%20style%3D%22margin%3A0%3Bheight%3A100vh%3Bdisplay%3Aflex%3Balign-items%3Acenter%3B\
     justify-content%3Acenter%3Bbackground%3A%23071719%3Bcolor%3A%23e5f1ef%3Bfont-family%3A\
     Segoe%20UI%2Csans-serif%22%3E%3Cdiv%20style%3D%22max-width%3A420px%3Btext-align%3Acenter%22%3E\
     %3Ch1%20style%3D%22font-size%3A18px%22%3ELyci%20не%20запустилась%3C%2Fh1%3E%3Cp%20style%3D%22\
     color%3A%2391aaa9%3Bfont-size%3A13px%3Bline-height%3A1.6%22%3EBackend%20не%20ответил%20за%2075%20\
     секунд.%20Проверь%20Python%2C%20PostgreSQL%20и%20лог%20в%20%25LOCALAPPDATA%25%5CLyci%5Clogs%3C%2Fp%3E\
     %3C%2Fdiv%3E%3C%2Fbody%3E"
        .to_string()
}

fn show_main(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

/// Пункт меню трея приводим в соответствие с состоянием.
fn sync_tray_check() {
    let enabled = CLICK_THROUGH.load(Ordering::SeqCst);
    if let Ok(guard) = THROUGH_ITEM.lock() {
        if let Some(item) = guard.as_ref() {
            let _ = item.set_checked(enabled);
        }
    }
}

/// Попросить frontend открыть окно персонажа (окно создаёт JS: он знает origin).
fn ask_open_character(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.eval("window.dispatchEvent(new CustomEvent('lyci:open-character'))");
    }
}

/// Включить/выключить сквозной режим окна персонажа и сообщить об этом UI.
///
/// Если окна ещё нет — состояние запоминается и окно открывается: при
/// монтировании страницы `CharacterApp` подхватит флаг и применит его.
fn set_click_through_window(app: &tauri::AppHandle, enabled: bool) {
    CLICK_THROUGH.store(enabled, Ordering::SeqCst);
    sync_tray_check();

    let Some(window) = app.get_webview_window("character") else {
        ask_open_character(app);
        return;
    };
    if window.set_ignore_cursor_events(enabled).is_ok() {
        let _ = app.emit_to("character", "lyci:click-through", enabled);
    }
}

fn toggle_click_through(app: &tauri::AppHandle) {
    let next = !CLICK_THROUGH.load(Ordering::SeqCst);
    set_click_through_window(app, next);
}

#[tauri::command]
fn set_click_through(app: tauri::AppHandle, enabled: bool) {
    set_click_through_window(&app, enabled);
}

#[tauri::command]
fn get_click_through() -> bool {
    CLICK_THROUGH.load(Ordering::SeqCst)
}

/// Отдать (и забрать) стартовое предупреждение — показывается один раз.
#[tauri::command]
fn get_startup_notice() -> Option<String> {
    STARTUP_NOTICE
        .lock()
        .ok()
        .and_then(|mut guard| guard.take())
}

fn build_tray(app: &tauri::AppHandle) -> tauri::Result<()> {
    let open = MenuItemBuilder::with_id("open", "Открыть Lyci").build(app)?;
    let character = MenuItemBuilder::with_id("character", "Окно персонажа").build(app)?;
    let through = CheckMenuItemBuilder::with_id("through", "Сквозной режим (Ctrl+Alt+L)")
        .checked(false)
        .build(app)?;
    let quit = MenuItemBuilder::with_id("quit", "Выход").build(app)?;
    let menu = MenuBuilder::new(app)
        .items(&[&open, &character, &through, &quit])
        .build()?;

    // Пункт «Сквозной режим» запоминаем, чтобы отмечать его галочкой.
    if let Ok(mut guard) = THROUGH_ITEM.lock() {
        *guard = Some(through.clone());
    }

    let mut builder = TrayIconBuilder::with_id("lyci")
        .tooltip("Lyci")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => show_main(app),
            "character" => {
                // Окно создаёт frontend: он знает origin backend-а и маршрут.
                if let Some(window) = app.get_webview_window("main") {
                    let _ =
                        window.eval("window.dispatchEvent(new CustomEvent('lyci:open-character'))");
                }
            }
            "through" => toggle_click_through(app),
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon);
    }
    builder.build(app)?;
    Ok(())
}

pub fn run() {
    #[cfg(target_os = "windows")]
    let _instance = match single_instance::acquire(&runtime_file()) {
        Ok(Some(guard)) => guard,
        Ok(None) => return,
        Err(error) => {
            eprintln!("{error}");
            return;
        }
    };
    let toggle = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::KeyL);
    let handler_shortcut = toggle.clone();

    tauri::Builder::default()
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, shortcut, event| {
                    if shortcut == &handler_shortcut && event.state() == ShortcutState::Pressed {
                        toggle_click_through(app);
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![
            set_click_through,
            get_click_through,
            get_startup_notice
        ])
        .setup(move |app| {
            // Если клавишу заняло другое приложение — не мешаем Lyci запуститься,
            // но предупредим пользователя, когда UI будет готов.
            if let Err(error) = app.global_shortcut().register(toggle.clone()) {
                let message = format!("Не удалось зарегистрировать Ctrl+Alt+L: {error}");
                eprintln!("Lyci: {message}");
                if let Ok(mut guard) = STARTUP_NOTICE.lock() {
                    *guard = Some(message);
                }
            }
            let handle = app.handle().clone();

            let window = WebviewWindowBuilder::new(
                app,
                "main",
                WebviewUrl::External("about:blank".parse().unwrap()),
            )
            .title("Lyci")
            .inner_size(1360.0, 880.0)
            .min_inner_size(1100.0, 720.0)
            .center()
            .visible(false)
            .build()?;

            let window_handle = window.clone();
            window.on_window_event(move |event| {
                // Закрытие окна прячет его в трей; выход — через меню трея.
                if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    let _ = window_handle.hide();
                }
            });

            build_tray(&handle)?;

            let nav_handle = handle.clone();
            let nav_window = window.clone();
            std::thread::spawn(move || {
                let url = resolve_url(&nav_handle);
                if let Ok(parsed) = url.parse() {
                    let _ = nav_window.navigate(parsed);
                }
                let _ = nav_window.show();
                let _ = nav_window.set_focus();
                // Первый ShowWindow в процессе Windows может подменить
                // стартовым SW_HIDE (например, при запуске из скрытого
                // bat-контекста). Повторный вызов показывает окно всегда.
                std::thread::sleep(Duration::from_millis(300));
                let _ = nav_window.show();
                let _ = nav_window.set_focus();
            });

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("не удалось собрать приложение Tauri")
        .run(|_app, event| {
            if let RunEvent::Exit = event {
                stop_backend();
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn health_requires_lyci_identity_and_runtime_pid() {
        for (assistant, pid, ok, expected) in [
            ("Lyci", 42, true, true),
            ("Other", 42, true, false),
            ("Lyci", 43, true, false),
            ("Lyci", 42, false, false),
        ] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            let worker = std::thread::spawn(move || {
                let (mut socket, _) = listener.accept().unwrap();
                let mut request = [0; 1024];
                socket.read(&mut request).unwrap();
                let body =
                    serde_json::json!({"assistant": assistant, "pid": pid, "ok": ok}).to_string();
                write!(
                    socket,
                    "HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{}",
                    body.len(),
                    body
                )
                .unwrap();
            });
            assert_eq!(backend_healthy(port, 42), expected);
            worker.join().unwrap();
        }
    }
}
