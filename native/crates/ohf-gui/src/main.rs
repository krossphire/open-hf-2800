//! `ohf-gui` — High-refresh-rate (60-144+ Hz) native `egui`/`wgpu` operator client for `open-hf-2800`.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod demo_seed;
mod rf_deck;
mod ui;
mod waterfall_gpu;

use std::path::PathBuf;
use std::sync::Arc;

use eframe::egui;
use ohf_app::{AppController, ClientConfig};

use crate::ui::OhfGuiApp;
use crate::waterfall_gpu::WaterfallGpuResources;

struct CliArgs {
    profile: Option<String>,
    capture_docs: Option<PathBuf>,
}

fn parse_cli_args() -> CliArgs {
    let mut profile = None;
    let mut capture_docs = None;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "--profile" || arg == "-p" {
            profile = args.next().filter(|s| !s.trim().is_empty());
        } else if let Some(rest) = arg.strip_prefix("--profile=") {
            if !rest.trim().is_empty() {
                profile = Some(rest.trim().to_owned());
            }
        } else if arg == "--capture-docs" {
            capture_docs = args.next().filter(|s| !s.trim().is_empty()).map(PathBuf::from);
        } else if let Some(rest) = arg.strip_prefix("--capture-docs=") {
            if !rest.trim().is_empty() {
                capture_docs = Some(PathBuf::from(rest.trim()));
            }
        }
    }
    CliArgs {
        profile,
        capture_docs,
    }
}

fn main() -> eframe::Result<()> {
    let cli = parse_cli_args();
    let title = match &cli.profile {
        Some(p) => format!("open-hf-2800 [{p}] — HF Digital Transceiver Client"),
        None => "open-hf-2800 — HF Digital Transceiver Client".to_owned(),
    };

    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title(title)
            .with_inner_size([1240.0, 820.0])
            .with_min_inner_size([920.0, 620.0]),
        renderer: eframe::Renderer::Wgpu,
        vsync: true,
        ..Default::default()
    };

    eframe::run_native(
        "open-hf-2800",
        options,
        Box::new(move |cc| {
            // Crisp dark SDR instrument theme
            let mut visuals = egui::Visuals::dark();
            visuals.panel_fill = egui::Color32::from_rgb(16, 21, 30);
            visuals.window_fill = egui::Color32::from_rgb(20, 26, 36);
            cc.egui_ctx.set_visuals(visuals);

            if let Some(wgpu_state) = &cc.wgpu_render_state {
                WaterfallGpuResources::init(wgpu_state);
            }

            let egui_ctx = cc.egui_ctx.clone();
            let wake_ui: Arc<dyn Fn() + Send + Sync> = Arc::new(move || {
                egui_ctx.request_repaint();
            });
            let cfg = if cli.capture_docs.is_some() {
                ClientConfig::default()
            } else {
                ClientConfig::load_profile(cli.profile.as_deref())
            };
            let ctrl = Arc::new(AppController::with_profile(cfg, cli.profile, wake_ui));
            if cli.capture_docs.is_some() {
                demo_seed::seed_demo_state(&mut ctrl.state.lock().unwrap());
            }
            Ok(Box::new(OhfGuiApp::new(ctrl, cli.capture_docs)))
        }),
    )
}
