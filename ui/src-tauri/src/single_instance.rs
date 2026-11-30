//! Один Desktop-процесс на runtime-профиль Windows.
use std::ffi::c_void;
use std::hash::{DefaultHasher, Hash, Hasher};

#[link(name = "kernel32")]
extern "system" {
    fn CreateMutexW(attributes: *const c_void, initial_owner: i32, name: *const u16)
        -> *mut c_void;
    fn GetLastError() -> u32;
    fn CloseHandle(handle: *mut c_void) -> i32;
}

#[link(name = "user32")]
extern "system" {
    fn FindWindowW(class: *const u16, title: *const u16) -> *mut c_void;
    fn ShowWindow(window: *mut c_void, command: i32) -> i32;
    fn SetForegroundWindow(window: *mut c_void) -> i32;
}

pub struct InstanceGuard(*mut c_void);

impl Drop for InstanceGuard {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}

pub fn acquire(runtime: &std::path::Path) -> Result<Option<InstanceGuard>, String> {
    let mut hasher = DefaultHasher::new();
    runtime.to_string_lossy().to_lowercase().hash(&mut hasher);
    let name: Vec<u16> = format!("Local\\Lyci.Desktop.{:x}\0", hasher.finish())
        .encode_utf16()
        .collect();
    unsafe {
        let handle = CreateMutexW(std::ptr::null(), 0, name.as_ptr());
        if handle.is_null() {
            return Err(format!("Не удалось создать mutex Lyci: {}", GetLastError()));
        }
        let guard = InstanceGuard(handle);
        if GetLastError() == 183 {
            let title: Vec<u16> = "Lyci\0".encode_utf16().collect();
            let window = FindWindowW(std::ptr::null(), title.as_ptr());
            if !window.is_null() {
                ShowWindow(window, 9); // SW_RESTORE
                SetForegroundWindow(window);
            }
            return Ok(None);
        }
        Ok(Some(guard))
    }
}
