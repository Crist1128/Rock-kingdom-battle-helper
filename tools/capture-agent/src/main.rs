//! 洛克王国世界识屏捕获 Agent 原型。
//!
//! 当前阶段只做本机环境诊断和窗口枚举，先验证 Rust + Windows 捕获路线是否可行。
//! 后续稳定帧流会在此基础上接入 Windows Graphics Capture，并只向现有后端发送 ROI 小图
//! 或识别摘要，避免把高频完整帧压到 FastAPI / React / SQLite 主流程。

use std::{
    env, fs,
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use image::{ImageBuffer, Rgba};
use serde::Serialize;
use windows::{
    Graphics::Capture::GraphicsCaptureSession,
    Win32::{
        Foundation::{BOOL, CloseHandle, HWND, LPARAM, RECT},
        Graphics::Gdi::{
            BI_RGB, BITMAPINFO, BITMAPINFOHEADER, BitBlt, CreateCompatibleBitmap,
            CreateCompatibleDC, DIB_RGB_COLORS, DeleteDC, DeleteObject, GetDC, GetDIBits,
            GetWindowDC, HDC, ReleaseDC, SRCCOPY, SelectObject,
        },
        System::Threading::{
            OpenProcess, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
            QueryFullProcessImageNameW,
        },
        UI::WindowsAndMessaging::{
            EnumWindows, GetWindowRect, GetWindowTextLengthW, GetWindowTextW,
            GetWindowThreadProcessId, IsWindowVisible,
        },
    },
    core::{Error, PWSTR, Result},
};

#[derive(Debug)]
struct WindowInfo {
    hwnd: HWND,
    hwnd_hex: String,
    process_id: u32,
    process_name: Option<String>,
    title: String,
    x: i32,
    y: i32,
    width: i32,
    height: i32,
}

#[derive(Debug)]
struct CapturedFrame {
    method: String,
    width: u32,
    height: u32,
    rgba: Vec<u8>,
    elapsed_ms: u128,
}

#[derive(Debug, Serialize)]
struct SerializableWindowInfo {
    hwnd_hex: String,
    process_id: u32,
    process_name: Option<String>,
    title: String,
    x: i32,
    y: i32,
    width: i32,
    height: i32,
}

#[derive(Debug, Serialize)]
struct CaptureStats {
    mean_luma: f64,
    non_black_ratio: f64,
    alpha_nonzero_ratio: f64,
    sample_count: usize,
}

#[derive(Debug, Serialize)]
struct CaptureInfo {
    method: String,
    image_path: String,
    width: u32,
    height: u32,
    size_bytes: u64,
    elapsed_ms: u128,
    stats: CaptureStats,
}

#[derive(Debug, Serialize)]
struct ProbeStatus {
    schema_version: String,
    checked_at_unix_ms: u128,
    graphics_capture_supported: bool,
    probe_status: String,
    target_keyword: Option<String>,
    window_found_count: usize,
    selected_window: Option<SerializableWindowInfo>,
    capture: Option<CaptureInfo>,
    message: String,
}

#[derive(Debug, Serialize)]
struct StreamStatus {
    schema_version: String,
    checked_at_unix_ms: u128,
    mode: String,
    running: bool,
    method: String,
    target_keyword: Option<String>,
    bind_addr: String,
    target_fps: u32,
    actual_fps_last_second: f64,
    frame_id: u64,
    captured_frames: u64,
    failed_frames: u64,
    elapsed_ms: u128,
    selected_window: SerializableWindowInfo,
    width: u32,
    height: u32,
    last_capture_ms: u128,
    last_encode_ms: u128,
    last_frame_bytes: usize,
    stats: CaptureStats,
    frame_url: String,
    frame_content_type: String,
    status_url: String,
    message: String,
}

fn main() -> Result<()> {
    let args: Vec<String> = env::args().collect();
    match args.get(1).map(String::as_str) {
        None | Some("env-check") => print_env_check(),
        Some("list-windows") => {
            let filter = args.get(2).map(String::as_str);
            print_windows(filter)
        }
        Some("probe-window") => {
            let keyword = args.get(2).map(String::as_str);
            let output_dir = args
                .get(3)
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from("data").join("capture_agent"));
            probe_window(keyword, &output_dir)
        }
        Some("stream-window") => {
            let keyword = args.get(2).map(String::as_str);
            let bind_addr = args.get(3).map(String::as_str).unwrap_or("127.0.0.1:17631");
            let target_fps = args
                .get(4)
                .and_then(|value| value.parse::<u32>().ok())
                .unwrap_or(15)
                .clamp(1, 60);
            stream_window(keyword, bind_addr, target_fps)
        }
        Some("-h" | "--help" | "help") => {
            print_help();
            Ok(())
        }
        Some(other) => {
            eprintln!("未知命令：{other}");
            print_help();
            std::process::exit(2);
        }
    }
}

fn print_help() {
    println!(
        "capture-agent\n\n\
         Usage:\n\
           capture-agent env-check\n\
                                           Check Windows Graphics Capture support\n\
           capture-agent list-windows [keyword]\n\
                                           List visible windows; filter by title/process/PID\n\
           capture-agent probe-window keyword [output_dir]\n\
                                           Capture one matched window frame to PNG/status files\n\
           capture-agent stream-window [keyword] [bind_addr] [FPS]\n\
                                           Continuous in-memory preview via /status.json and /frame.bmp\n\
           capture-agent help               Show this help\n"
    );
}

fn print_env_check() -> Result<()> {
    let graphics_capture_supported = GraphicsCaptureSession::IsSupported().unwrap_or(false);
    let visible_window_count = enumerate_windows()?.len();

    println!("capture-agent 环境诊断");
    println!("  crate 版本: {}", env!("CARGO_PKG_VERSION"));
    println!("  Rust 目标 OS: {}", env::consts::OS);
    println!("  Rust 目标 ARCH: {}", env::consts::ARCH);
    println!(
        "  Windows Graphics Capture 支持: {}",
        if graphics_capture_supported {
            "yes"
        } else {
            "no"
        }
    );
    println!("  当前可见窗口数量: {visible_window_count}");
    println!();
    if graphics_capture_supported {
        println!("结论: 基础环境满足首选 Rust + Windows Graphics Capture 路线。");
    } else {
        println!(
            "结论: 当前系统未报告 Windows Graphics Capture 可用；可先枚举窗口，但暂不适合进入稳定帧流。"
        );
    }
    Ok(())
}

fn probe_window(keyword: Option<&str>, output_dir: &Path) -> Result<()> {
    let started = Instant::now();
    let graphics_capture_supported = GraphicsCaptureSession::IsSupported().unwrap_or(false);
    let keyword = keyword.unwrap_or("").trim();
    let windows = enumerate_windows()?;
    let matched: Vec<&WindowInfo> = windows
        .iter()
        .filter(|window| keyword.is_empty() || window.matches_keyword(&keyword.to_lowercase()))
        .collect();

    fs::create_dir_all(output_dir)?;
    let status_path = output_dir.join("status.json");
    let image_path = output_dir.join("latest_capture.png");

    if matched.is_empty() {
        let status = ProbeStatus {
            schema_version: "capture_agent_status_v1".to_string(),
            checked_at_unix_ms: now_unix_ms(),
            graphics_capture_supported,
            probe_status: "window_not_found".to_string(),
            target_keyword: (!keyword.is_empty()).then(|| keyword.to_string()),
            window_found_count: 0,
            selected_window: None,
            capture: None,
            message: if keyword.is_empty() {
                "没有找到可见窗口。".to_string()
            } else {
                format!("没有找到标题包含“{keyword}”的可见窗口。")
            },
        };
        write_status(&status_path, &status)?;
        println!("{}", status.message);
        println!("状态文件: {}", status_path.display());
        return Ok(());
    }

    let selected = select_best_match(&matched, keyword);
    let capture_result = capture_window_gdi(selected);
    let (probe_status, capture, message) = match capture_result {
        Ok(frame) => {
            let image = ImageBuffer::<Rgba<u8>, _>::from_raw(frame.width, frame.height, frame.rgba)
                .ok_or_else(Error::from_win32)?;
            image.save(&image_path).map_err(|_| Error::from_win32())?;
            let size_bytes = fs::metadata(&image_path)
                .map(|metadata| metadata.len())
                .unwrap_or(0);
            let stats = analyze_capture(image.as_raw());
            (
                "captured".to_string(),
                Some(CaptureInfo {
                    method: frame.method.clone(),
                    image_path: image_path.to_string_lossy().to_string(),
                    width: frame.width,
                    height: frame.height,
                    size_bytes,
                    elapsed_ms: frame.elapsed_ms,
                    stats,
                }),
                format!(
                    "已读取窗口“{}”的一帧，用时 {} ms；总探测用时 {} ms。",
                    selected.title,
                    frame.elapsed_ms,
                    started.elapsed().as_millis()
                ),
            )
        }
        Err(error) => (
            "capture_failed".to_string(),
            None,
            format!("找到窗口“{}”，但截图失败：{error}", selected.title),
        ),
    };

    let status = ProbeStatus {
        schema_version: "capture_agent_status_v1".to_string(),
        checked_at_unix_ms: now_unix_ms(),
        graphics_capture_supported,
        probe_status,
        target_keyword: (!keyword.is_empty()).then(|| keyword.to_string()),
        window_found_count: matched.len(),
        selected_window: Some(selected.to_serializable()),
        capture,
        message,
    };
    write_status(&status_path, &status)?;
    println!("{}", status.message);
    println!("状态文件: {}", status_path.display());
    if status.capture.is_some() {
        println!("截图文件: {}", image_path.display());
    }
    Ok(())
}

fn stream_window(keyword: Option<&str>, bind_addr: &str, target_fps: u32) -> Result<()> {
    let keyword = keyword.unwrap_or("NRC-Win64-Shipping").trim();
    let windows = enumerate_windows()?;
    let matched: Vec<&WindowInfo> = windows
        .iter()
        .filter(|window| keyword.is_empty() || window.matches_keyword(&keyword.to_lowercase()))
        .collect();
    if matched.is_empty() {
        eprintln!("没有找到匹配窗口：{keyword}");
        std::process::exit(1);
    }
    let selected = select_best_match(&matched, keyword);
    let listener = TcpListener::bind(bind_addr).map_err(|_| Error::from_win32())?;
    listener
        .set_nonblocking(true)
        .map_err(|_| Error::from_win32())?;

    println!("capture-agent 连续截屏测试已启动");
    println!("  匹配关键词: {keyword}");
    println!("  窗口: {} / pid={}", selected.title, selected.process_id);
    println!("  预览地址: http://{bind_addr}/frame.bmp  状态: http://{bind_addr}/status.json");
    println!("  目标 FPS: {target_fps}");
    println!("  提示: 按 Ctrl+C 停止；当前 GDI 测试会读取窗口可见画面。");

    let started = Instant::now();
    let frame_interval = Duration::from_secs_f64(1.0 / f64::from(target_fps));
    let mut latest_frame: Option<Vec<u8>> = None;
    let mut latest_status: Option<StreamStatus> = None;
    let mut frame_id = 0u64;
    let mut captured_frames = 0u64;
    let mut failed_frames = 0u64;
    let mut second_started = Instant::now();
    let mut frames_this_second = 0u64;
    let mut actual_fps_last_second = 0.0f64;

    loop {
        let frame_started = Instant::now();
        match capture_window_gdi(selected) {
            Ok(frame) => {
                let encode_started = Instant::now();
                let stats = analyze_capture(&frame.rgba);
                match encode_frame_bmp(&frame) {
                    Ok(frame_payload) => {
                        frame_id += 1;
                        captured_frames += 1;
                        frames_this_second += 1;
                        let encode_ms = encode_started.elapsed().as_millis();
                        let frame_bytes = frame_payload.len();
                        latest_frame = Some(frame_payload);
                        latest_status = Some(StreamStatus {
                            schema_version: "capture_agent_stream_status_v1".to_string(),
                            checked_at_unix_ms: now_unix_ms(),
                            mode: "stream_window_memory_preview".to_string(),
                            running: true,
                            method: format!("{}_bmp_memory_http", frame.method),
                            target_keyword: (!keyword.is_empty()).then(|| keyword.to_string()),
                            bind_addr: bind_addr.to_string(),
                            target_fps,
                            actual_fps_last_second,
                            frame_id,
                            captured_frames,
                            failed_frames,
                            elapsed_ms: started.elapsed().as_millis(),
                            selected_window: selected.to_serializable(),
                            width: frame.width,
                            height: frame.height,
                            last_capture_ms: frame.elapsed_ms,
                            last_encode_ms: encode_ms,
                            last_frame_bytes: frame_bytes,
                            stats,
                            frame_url: "/frame.bmp".to_string(),
                            frame_content_type: "image/bmp".to_string(),
                            status_url: "/status.json".to_string(),
                            message: "连续截屏测试运行中；最新帧只保存在 Agent 内存中。"
                                .to_string(),
                        });
                    }
                    Err(error) => {
                        failed_frames += 1;
                        eprintln!("PNG 编码失败: {error}");
                    }
                }
            }
            Err(error) => {
                failed_frames += 1;
                eprintln!("截图失败: {error}");
            }
        }

        if second_started.elapsed() >= Duration::from_secs(1) {
            actual_fps_last_second = round3(
                frames_this_second as f64 / second_started.elapsed().as_secs_f64().max(0.001),
            );
            frames_this_second = 0;
            second_started = Instant::now();
            println!(
                "frame={} fps={actual_fps_last_second:.3} capture={}ms encode={}ms bytes={} failed={}",
                frame_id,
                latest_status
                    .as_ref()
                    .map_or(0, |status| status.last_capture_ms),
                latest_status
                    .as_ref()
                    .map_or(0, |status| status.last_encode_ms),
                latest_status
                    .as_ref()
                    .map_or(0, |status| status.last_frame_bytes),
                failed_frames
            );
        }

        serve_pending_http_requests(&listener, latest_frame.as_deref(), latest_status.as_ref());

        let elapsed = frame_started.elapsed();
        if elapsed < frame_interval {
            thread::sleep(frame_interval - elapsed);
        }
    }
}

fn print_windows(filter: Option<&str>) -> Result<()> {
    let filter_lower = filter.map(str::to_lowercase);
    let windows = enumerate_windows()?;
    let matched: Vec<&WindowInfo> = windows
        .iter()
        .filter(|window| {
            filter_lower
                .as_ref()
                .is_none_or(|needle| window.matches_keyword(needle))
        })
        .collect();

    println!("可见窗口: {} / {}", matched.len(), windows.len());
    for window in matched {
        println!(
            "{}  pid={}  process={}  {}x{}+{}+{}  {}",
            window.hwnd_hex,
            window.process_id,
            window.process_name.as_deref().unwrap_or("-"),
            window.width,
            window.height,
            window.x,
            window.y,
            window.title
        );
    }
    Ok(())
}

fn encode_frame_bmp(frame: &CapturedFrame) -> Result<Vec<u8>> {
    let width = frame.width;
    let height = frame.height;
    let pixel_bytes = (width as usize) * (height as usize) * 4;
    let file_size = 14usize + 40usize + pixel_bytes;
    let mut output = Vec::with_capacity(file_size);

    output.extend_from_slice(b"BM");
    output.extend_from_slice(&(file_size as u32).to_le_bytes());
    output.extend_from_slice(&[0u8; 4]);
    output.extend_from_slice(&(54u32).to_le_bytes());

    output.extend_from_slice(&(40u32).to_le_bytes());
    output.extend_from_slice(&(width as i32).to_le_bytes());
    output.extend_from_slice(&(-(height as i32)).to_le_bytes());
    output.extend_from_slice(&(1u16).to_le_bytes());
    output.extend_from_slice(&(32u16).to_le_bytes());
    output.extend_from_slice(&(0u32).to_le_bytes());
    output.extend_from_slice(&(pixel_bytes as u32).to_le_bytes());
    output.extend_from_slice(&(2835u32).to_le_bytes());
    output.extend_from_slice(&(2835u32).to_le_bytes());
    output.extend_from_slice(&(0u32).to_le_bytes());
    output.extend_from_slice(&(0u32).to_le_bytes());

    for pixel in frame.rgba.chunks_exact(4) {
        output.push(pixel[2]);
        output.push(pixel[1]);
        output.push(pixel[0]);
        output.push(pixel[3]);
    }
    Ok(output)
}

fn serve_pending_http_requests(
    listener: &TcpListener,
    latest_frame: Option<&[u8]>,
    latest_status: Option<&StreamStatus>,
) {
    loop {
        match listener.accept() {
            Ok((mut stream, _addr)) => {
                handle_http_request(&mut stream, latest_frame, latest_status)
            }
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => break,
            Err(error) => {
                eprintln!("HTTP 预览请求失败: {error}");
                break;
            }
        }
    }
}

fn handle_http_request(
    stream: &mut TcpStream,
    latest_frame: Option<&[u8]>,
    latest_status: Option<&StreamStatus>,
) {
    let mut buffer = [0u8; 2048];
    let bytes_read = match stream.read(&mut buffer) {
        Ok(size) => size,
        Err(error) => {
            eprintln!("读取 HTTP 请求失败: {error}");
            return;
        }
    };
    let request = String::from_utf8_lossy(&buffer[..bytes_read]);
    let path = request
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .unwrap_or("/");

    match path.split('?').next().unwrap_or("/") {
        "/" => write_http_response(
            stream,
            "200 OK",
            "text/html; charset=utf-8",
            b"<html><body><h1>capture-agent stream</h1><p>Use /frame.bmp or /status.json.</p></body></html>",
        ),
        "/status.json" => {
            if let Some(status) = latest_status {
                match serde_json::to_vec_pretty(status) {
                    Ok(payload) => {
                        write_http_response(stream, "200 OK", "application/json; charset=utf-8", &payload)
                    }
                    Err(error) => write_http_response(
                        stream,
                        "500 Internal Server Error",
                        "text/plain; charset=utf-8",
                        format!("serialize status failed: {error}").as_bytes(),
                    ),
                }
            } else {
                write_http_response(
                    stream,
                    "503 Service Unavailable",
                    "application/json; charset=utf-8",
                    br#"{"running":true,"message":"no frame captured yet"}"#,
                );
            }
        }
        "/frame.bmp" => {
            if let Some(frame) = latest_frame {
                write_http_response(stream, "200 OK", "image/bmp", frame);
            } else {
                write_http_response(
                    stream,
                    "503 Service Unavailable",
                    "text/plain; charset=utf-8",
                    b"no frame captured yet",
                );
            }
        }
        _ => write_http_response(
            stream,
            "404 Not Found",
            "text/plain; charset=utf-8",
            b"not found",
        ),
    }
}

fn write_http_response(stream: &mut TcpStream, status: &str, content_type: &str, body: &[u8]) {
    let headers = format!(
        "HTTP/1.1 {status}\r\n\
         Content-Type: {content_type}\r\n\
         Content-Length: {}\r\n\
         Cache-Control: no-store, no-cache, must-revalidate, max-age=0\r\n\
         Access-Control-Allow-Origin: *\r\n\
         Connection: close\r\n\r\n",
        body.len()
    );
    if let Err(error) = stream.write_all(headers.as_bytes()) {
        eprintln!("写入 HTTP 响应头失败: {error}");
        return;
    }
    if let Err(error) = stream.write_all(body) {
        eprintln!("写入 HTTP 响应体失败: {error}");
    }
}

fn select_best_match<'a>(matched: &'a [&WindowInfo], keyword: &str) -> &'a WindowInfo {
    if keyword.is_empty() {
        return matched[0];
    }
    let normalized_keyword = keyword.trim().to_lowercase();
    *matched
        .iter()
        .min_by_key(|window| {
            let normalized_title = window.title.trim().to_lowercase();
            let normalized_process = window
                .process_name
                .as_deref()
                .unwrap_or("")
                .trim()
                .to_lowercase();
            let area_score = -i64::from(window.width) * i64::from(window.height);
            let exact_score = if normalized_title == normalized_keyword {
                0
            } else if normalized_process == normalized_keyword {
                1
            } else if normalized_title.starts_with(&normalized_keyword) {
                2
            } else if normalized_process.starts_with(&normalized_keyword) {
                3
            } else {
                4
            };
            (
                exact_score,
                area_score,
                normalized_title.len(),
                window.hwnd_hex.clone(),
            )
        })
        .expect("matched windows should not be empty")
}

fn enumerate_windows() -> Result<Vec<WindowInfo>> {
    let mut windows = Vec::<WindowInfo>::new();
    let lparam = LPARAM((&mut windows as *mut Vec<WindowInfo>) as isize);

    // SAFETY: 回调只在 EnumWindows 调用期间同步使用 lparam，lparam 指向当前栈帧中
    // 有效的 Vec<WindowInfo>；回调不会保存该指针。
    let ok = unsafe { EnumWindows(Some(enum_windows_proc), lparam) };
    if ok.is_ok() {
        Ok(windows)
    } else {
        Err(Error::from_win32())
    }
}

unsafe extern "system" fn enum_windows_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
    // SAFETY: lparam 由 enumerate_windows 传入，指向有效 Vec<WindowInfo>。
    let windows = unsafe { &mut *(lparam.0 as *mut Vec<WindowInfo>) };

    // SAFETY: hwnd 由系统枚举提供。
    if !unsafe { IsWindowVisible(hwnd) }.as_bool() {
        return BOOL(1);
    }

    // SAFETY: hwnd 由系统枚举提供。
    let title_len = unsafe { GetWindowTextLengthW(hwnd) };
    if title_len <= 0 {
        return BOOL(1);
    }

    let mut title_buf = vec![0u16; title_len as usize + 1];
    // SAFETY: title_buf 是可写 UTF-16 缓冲区，长度包含结尾 NUL。
    let copied = unsafe { GetWindowTextW(hwnd, &mut title_buf) };
    if copied <= 0 {
        return BOOL(1);
    }
    let title = String::from_utf16_lossy(&title_buf[..copied as usize]);
    if title.trim().is_empty() {
        return BOOL(1);
    }

    let mut rect = RECT::default();
    // SAFETY: rect 是有效输出参数，hwnd 由系统枚举提供。
    if unsafe { GetWindowRect(hwnd, &mut rect) }.is_err() {
        return BOOL(1);
    }
    let width = rect.right - rect.left;
    let height = rect.bottom - rect.top;
    if width <= 0 || height <= 0 {
        return BOOL(1);
    }
    if is_minimized_rect(rect.left, rect.top, width, height) {
        return BOOL(1);
    }

    let mut process_id = 0u32;
    // SAFETY: hwnd 由系统枚举提供，process_id 是有效输出参数。
    unsafe { GetWindowThreadProcessId(hwnd, Some(&mut process_id)) };
    let process_name = process_name_by_id(process_id);

    windows.push(WindowInfo {
        hwnd,
        hwnd_hex: format!("0x{:X}", hwnd.0 as usize),
        process_id,
        process_name,
        title,
        x: rect.left,
        y: rect.top,
        width,
        height,
    });

    BOOL(1)
}

impl WindowInfo {
    fn matches_keyword(&self, keyword_lower: &str) -> bool {
        self.title.to_lowercase().contains(keyword_lower)
            || self
                .process_name
                .as_deref()
                .is_some_and(|name| name.to_lowercase().contains(keyword_lower))
            || self.process_id.to_string() == keyword_lower.trim()
    }

    fn to_serializable(&self) -> SerializableWindowInfo {
        let (x, y, width, height) =
            current_window_rect(self).unwrap_or((self.x, self.y, self.width, self.height));
        SerializableWindowInfo {
            hwnd_hex: self.hwnd_hex.clone(),
            process_id: self.process_id,
            process_name: self.process_name.clone(),
            title: self.title.clone(),
            x,
            y,
            width,
            height,
        }
    }
}

fn current_window_rect(window: &WindowInfo) -> Option<(i32, i32, i32, i32)> {
    let mut rect = RECT::default();
    // SAFETY: rect 是有效输出参数，hwnd 来自系统枚举。
    if unsafe { GetWindowRect(window.hwnd, &mut rect) }.is_err() {
        return None;
    }
    let width = rect.right - rect.left;
    let height = rect.bottom - rect.top;
    if width <= 0 || height <= 0 || is_minimized_rect(rect.left, rect.top, width, height) {
        return None;
    }
    Some((rect.left, rect.top, width, height))
}

fn is_minimized_rect(x: i32, y: i32, width: i32, height: i32) -> bool {
    x <= -30000 || y <= -30000 || width < 300 || height < 200
}

fn process_name_by_id(process_id: u32) -> Option<String> {
    if process_id == 0 {
        return None;
    }
    // SAFETY: process_id 来自系统窗口枚举；句柄若成功打开会在函数返回前关闭。
    let process =
        unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process_id) }.ok()?;

    let mut buffer = vec![0u16; 32768];
    let mut size = buffer.len() as u32;
    // SAFETY: buffer 是可写 UTF-16 缓冲区，size 传入缓冲区长度并由系统写回实际长度。
    let query_result = unsafe {
        QueryFullProcessImageNameW(
            process,
            PROCESS_NAME_WIN32,
            PWSTR(buffer.as_mut_ptr()),
            &mut size,
        )
    };
    // SAFETY: process 是 OpenProcess 返回的有效句柄。
    let _ = unsafe { CloseHandle(process) };
    query_result.ok()?;

    let full_path = String::from_utf16_lossy(&buffer[..size as usize]);
    Path::new(&full_path)
        .file_stem()
        .and_then(|stem| stem.to_str())
        .map(str::to_string)
        .or(Some(full_path))
}

fn capture_window_gdi(window: &WindowInfo) -> Result<CapturedFrame> {
    let started = Instant::now();
    let Some((x, y, width, height)) = current_window_rect(window) else {
        return Err(Error::from_win32());
    };

    match capture_screen_rect(x, y, width, height, started) {
        Ok(screen_frame) => Ok(screen_frame),
        Err(error) => {
            eprintln!("visible screen rect capture failed, fallback to window DC: {error}");
            capture_window_dc(window, width, height, started)
        }
    }
}

fn capture_window_dc(
    window: &WindowInfo,
    width: i32,
    height: i32,
    started: Instant,
) -> Result<CapturedFrame> {
    // SAFETY: window.hwnd comes from system enumeration; capture_from_dc releases GDI resources.
    unsafe {
        let source_dc = GetWindowDC(window.hwnd);
        capture_from_dc(
            source_dc,
            window.hwnd,
            0,
            0,
            width,
            height,
            "gdi_window_dc_bitblt",
            started,
        )
    }
}

fn capture_screen_rect(
    x: i32,
    y: i32,
    width: i32,
    height: i32,
    started: Instant,
) -> Result<CapturedFrame> {
    // SAFETY: GetDC(HWND::default()) obtains the desktop DC; capture_from_dc releases it.
    unsafe {
        let source_dc = GetDC(HWND::default());
        capture_from_dc(
            source_dc,
            HWND::default(),
            x,
            y,
            width,
            height,
            "gdi_screen_dc_visible_rect_bitblt",
            started,
        )
    }
}

unsafe fn capture_from_dc(
    source_dc: HDC,
    release_hwnd: HWND,
    source_x: i32,
    source_y: i32,
    width: i32,
    height: i32,
    method: &str,
    started: Instant,
) -> Result<CapturedFrame> {
    if source_dc.0.is_null() {
        return Err(Error::from_win32());
    }

    let memory_dc = unsafe { CreateCompatibleDC(source_dc) };
    if memory_dc.0.is_null() {
        unsafe { ReleaseDC(release_hwnd, source_dc) };
        return Err(Error::from_win32());
    }

    let bitmap = unsafe { CreateCompatibleBitmap(source_dc, width, height) };
    if bitmap.0.is_null() {
        let _ = unsafe { DeleteDC(memory_dc) };
        unsafe { ReleaseDC(release_hwnd, source_dc) };
        return Err(Error::from_win32());
    }

    let old_object = unsafe { SelectObject(memory_dc, bitmap) };
    let blit_result = unsafe {
        BitBlt(
            memory_dc, 0, 0, width, height, source_dc, source_x, source_y, SRCCOPY,
        )
    };
    let mut bmi = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: width,
            biHeight: -height,
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };
    let buffer_len = (width as usize) * (height as usize) * 4;
    let mut bgra = vec![0u8; buffer_len];
    let lines = if blit_result.is_ok() {
        unsafe {
            GetDIBits(
                memory_dc,
                bitmap,
                0,
                height as u32,
                Some(bgra.as_mut_ptr().cast()),
                &mut bmi,
                DIB_RGB_COLORS,
            )
        }
    } else {
        0
    };

    if !old_object.0.is_null() {
        unsafe { SelectObject(memory_dc, old_object) };
    }
    let _ = unsafe { DeleteObject(bitmap) };
    let _ = unsafe { DeleteDC(memory_dc) };
    unsafe { ReleaseDC(release_hwnd, source_dc) };

    if blit_result.is_err() || lines <= 0 {
        return Err(Error::from_win32());
    }

    for pixel in bgra.chunks_exact_mut(4) {
        pixel.swap(0, 2);
        pixel[3] = 255;
    }

    Ok(CapturedFrame {
        method: method.to_string(),
        width: width as u32,
        height: height as u32,
        rgba: bgra,
        elapsed_ms: started.elapsed().as_millis(),
    })
}

fn analyze_capture(rgba: &[u8]) -> CaptureStats {
    let mut sample_count = 0usize;
    let mut luma_sum = 0.0f64;
    let mut non_black = 0usize;
    let mut alpha_nonzero = 0usize;
    for pixel in rgba.chunks_exact(4).step_by(97) {
        sample_count += 1;
        let r = f64::from(pixel[0]);
        let g = f64::from(pixel[1]);
        let b = f64::from(pixel[2]);
        let a = pixel[3];
        let luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        luma_sum += luma;
        if luma > 5.0 {
            non_black += 1;
        }
        if a > 0 {
            alpha_nonzero += 1;
        }
    }
    if sample_count == 0 {
        return CaptureStats {
            mean_luma: 0.0,
            non_black_ratio: 0.0,
            alpha_nonzero_ratio: 0.0,
            sample_count: 0,
        };
    }
    CaptureStats {
        mean_luma: round3(luma_sum / sample_count as f64),
        non_black_ratio: round3(non_black as f64 / sample_count as f64),
        alpha_nonzero_ratio: round3(alpha_nonzero as f64 / sample_count as f64),
        sample_count,
    }
}

fn write_status(path: &Path, status: &ProbeStatus) -> Result<()> {
    let payload = serde_json::to_string_pretty(status).map_err(|_| Error::from_win32())?;
    fs::write(path, format!("{payload}\n"))?;
    Ok(())
}

fn now_unix_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis())
        .unwrap_or(0)
}

fn round3(value: f64) -> f64 {
    (value * 1000.0).round() / 1000.0
}
