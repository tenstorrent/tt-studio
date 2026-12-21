# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Setup orchestration: the phased _run() flow + early-exit dispatch."""

import os
import shutil
import sys
import subprocess
import time
from rich.text import Text
from datetime import datetime
from tt_setup import install_mode
from tt_setup.startup_checks import check_startup_freshness
from tt_setup.console import _fmt_duration, add_note, begin_phase, build_note, confirm, console, end_phase, end_run, events, get_notes, is_verbose, no_clear, notice_panel, ready_panel, register_setup_phases, rename_phase, show_detail, step, steps_panel, stop_active_phase
from tt_setup.constants import *
from tt_setup.logging import startup_log
from tt_setup.logo import intro_enabled, play_intro
from tt_setup.shell import check_tt_smi, display_welcome_banner, launch_context, resolve_hardware_label, run_preflight_checks
from tt_setup.docker_diag import classify_pull_failure, handle_docker_compose_result, run_docker_compose_with_progress, suggest_pip_fixes
from tt_setup.docker import (
    build_docker_compose_command,
    check_docker_access,
    check_docker_installation,
    detect_foreign_tt_studio_stacks,
    detect_tt_hardware,
    fix_docker_issues,
    prepare_docker_socket_path,
    remove_docker_control_container,
    stop_tt_studio_stack,
)
from tt_setup.env_config import (
    configure_environment_sequentially,
    get_env_var,
    parse_boolean_env,
    save_setup_config,
    set_app_version_env,
    write_env_var,
)
from tt_setup.image_source import BUILD_REASON_FRONTEND, DEFAULT_IMAGE_REGISTRY, decide_image_source, describe_pull_fallback, frontend_config_drift, images_present_locally, is_worktree_dirty, required_image_refs
from tt_setup.bug_report import report_bug
from tt_setup.shortcut import install_shortcut, maybe_offer_shortcut, maybe_repair_shortcut, uninstall_shortcut
from tt_setup.switch import switch_checkout
from tt_setup.release import make_rc_branch, merge_rc_branch, update_rc_branch
from tt_setup.cleanup import cleanup_resources, purge_models
from tt_setup.services import (
    check_and_free_ports,
    cleanup_docker_control_service,
    ensure_frontend_dependencies,
    get_backend_port,
    get_frontend_config,
    report_service_failure,
    resolve_backend_port,
    setup_fastapi_environment,
    snapshot_health,
    start_fastapi_server,
    wait_for_all_services,
    wait_for_frontend_and_open_browser,
)
from tt_setup.inference_server import (
    _sync_model_catalog,
    catalog_matches_artifact,
    setup_artifact_with_fallback,
)
from tt_setup.model_manager import setup_tt_model_manager
from tt_setup.artifact_sources import artifact_rows, load_artifact_sources, record_artifact_sources
from tt_setup.model_support import (
    default_artifact_version,
    describe_community_source,
    describe_list_source,
    enrich_community_catalog,
    fetch_model_support,
    refresh_community_catalog,
    save_model_support,
)
from tt_setup.spdx import add_spdx_headers, check_spdx_headers


def _qb2_configured():
    """Whether this deployment is explicitly configured as a QB2.

    Defaults to FALSE — the strict QB2 tt-smi verification is opt-in, so a dev
    laptop, cloud mode, or a different board isn't held to it. Turn it on by
    setting IS_QB2=true (the tt_qb2_launch release branch ships with it set; see
    CONTRIBUTING.md → Release Process). This is independent of
    TT_INFERENCE_ARTIFACT_BRANCH, which only selects the inference-server version.
    """
    return parse_boolean_env(get_env_var("IS_QB2", "false"))


def show_ready_panel(args, run_start=None, hardware_label=None, is_deployed_mode=None):
    """Render the "TT Studio is ready" summary panel from live probes.

    Shared by the end of a normal startup and the standalone re-view
    (`python run.py --info`). When run_start is None (the --info case) the
    "Ready in …" line is omitted and the hardware label is (re)probed via tt-smi
    rather than reused from Phase 1.
    """
    if is_deployed_mode is None:
        is_deployed_mode = parse_boolean_env(get_env_var("VITE_ENABLE_DEPLOYED", "false"))

    fastapi_enabled = not args.skip_fastapi and not is_deployed_mode and os.path.exists(FASTAPI_PID_FILE)
    # Docker Control is a Compose-managed internal service; it no longer has a
    # host PID file or public URL.
    docker_control_enabled = not args.skip_docker_control

    # Hardware — reuse the Phase-1 label when given, else probe tt-smi now (--info).
    if hardware_label is None:
        tt_status, tt_detail, tt_board = None, "", ""
        tt_smi_present = bool(shutil.which("tt-smi"))
        if tt_smi_present:
            tt_status, tt_detail, tt_board = check_tt_smi()
        # Verify QB2 only when configured (IS_QB2=true, opt-in) AND tt-smi actually
        # ran — without tt-smi there's nothing to compare against, so the label
        # just reflects what's detected rather than a "couldn't confirm" warning.
        hardware_label, _ = resolve_hardware_label(
            tt_status, tt_detail, tt_board, _qb2_configured() and tt_smi_present,
            hw_present=detect_tt_hardware())

    # Only the app URL by default — FastAPI / Docker Control fold into --verbose.
    endpoints = [("URL", "http://localhost:3000", "http://localhost:3000/")]
    if is_verbose() and fastapi_enabled:
        endpoints.append(("FastAPI", "http://localhost:8001", "http://localhost:8001/"))

    health = snapshot_health([health_url for _, _, health_url in endpoints])
    rows = [(label, url, "up" if health.get(health_url) else "starting")
            for label, url, health_url in endpoints]

    mode_parts = ["AI Playground"] if is_deployed_mode else ["Local"]
    if args.dev:
        mode_parts.append("Dev")
    if detect_tt_hardware():
        mode_parts.append("TT Hardware")
    rows.append(("Mode", " + ".join(mode_parts)))
    rows.append(("Hardware", hardware_label or "No accelerator (remote/cloud mode)"))
    # Which inference server / model manager copy is in use, and whose it is.
    if fastapi_enabled:
        rows.extend(artifact_rows(load_artifact_sources()))

    # Search Agent (Tavily) status — enabled only when a real key is set.
    tavily = get_env_var("TAVILY_API_KEY", "")
    if tavily and tavily != "tavily-api-key-not-configured":
        rows.append(("Search Agent", "[success]Enabled[/success] · Tavily configured"))
    else:
        rows.append(("Search Agent", "[warning]Disabled[/warning] · set TAVILY_API_KEY (app.tavily.com)"))

    footer = []
    if run_start is not None:
        footer.append(f"[muted]Ready in {_fmt_duration(time.monotonic() - run_start)} · 5 phases[/muted]")
    footer.append(f"[muted]Stop · {LAUNCH_CMD} --stop[/muted]")
    footer.append(f"[muted]Logs · {LAUNCH_CMD} --logs[/muted]")
    if is_verbose():
        if fastapi_enabled:
            footer.append(f"[muted]     · tail -f {MODEL_RUN_LOG_FILE}[/muted]")
        if docker_control_enabled:
            footer.append(f"[muted]     · tail -f {DOCKER_CONTROL_LOG_FILE}[/muted]")
    footer.append(f"[muted]Info · {LAUNCH_CMD} --info[/muted]")
    footer.append(f"[muted]Help · {LAUNCH_CMD} --help[/muted]")

    console.print()
    console.print(ready_panel("TT Studio is ready", rows, footer))
    console.print()


def _auto_deploy_query(model, device_id):
    """Build the `?auto-deploy=…` query string for the browser (UI-driven) path.
    Includes device-id only when explicitly set; omitting it lets the backend
    allocate a slot based on the model's requirements."""
    from urllib.parse import urlencode

    query = {"auto-deploy": model}
    if device_id is not None:
        query["device-id"] = device_id
    return f"?{urlencode(query)}"


def _preflight_device_availability(args):
    """Fast-reject a `--device-id`-pinned deploy when the requested chip slots are
    already occupied, *before* the full stack-up / browser open.

    Only runs when a model and explicit chip slots are both set. Queries the
    backend chip-status endpoint with a short timeout; if the backend isn't up
    yet (fresh boot) or the check can't complete, it silently returns and lets
    the deploy-time allocator stay the authoritative guard. This just moves the
    common "chips busy" rejection to the front so a re-run against occupied
    devices fails in a second instead of after a ~50s startup."""
    model = getattr(args, "auto_deploy", None)
    device_id = getattr(args, "device_id", None)
    if not model or not device_id:
        return
    try:
        requested = [int(x.strip()) for x in str(device_id).split(",") if x.strip() != ""]
    except ValueError:
        return  # malformed — Typer already validated; let the backend re-check
    if not requested:
        return

    dh = _load_deploy_driver()
    if dh is None:
        return
    client = dh.Client("http://localhost:8000", proxy=False)
    try:
        st, data = client.get("chip_status", timeout=5)
    except Exception:
        return  # backend not reachable yet — deploy-time guard will handle it
    if st != 200 or not isinstance(data, dict):
        return

    slots = {s.get("slot_id"): s for s in data.get("slots", []) if isinstance(s, dict)}
    busy = []
    for slot in requested:
        info = slots.get(slot)
        if info and info.get("status") == "occupied":
            occupant = info.get("model_name") or "another model"
            busy.append(f"chip {slot} — in use by {occupant}")
    if not busy:
        return

    lines = [f"Requested --device-id {device_id}, but:"] + busy
    lines.append("")
    lines.append(f"Free the chips (stop that model in the UI, or {LAUNCH_CMD} --stop) or")
    lines.append("pick different slots, then re-run.")
    console.print(notice_panel("Requested chips are busy", lines, border_style="error"))
    sys.exit(1)


def _load_deploy_driver():
    """Import ci/deploy_healthcheck.py as a module (it's import-safe: all argparse/
    tee/report machinery lives under a guarded main()). Returns the module, or
    None if it's missing."""
    import importlib.util

    dh_path = os.path.join(TT_STUDIO_ROOT, "ci", "deploy_healthcheck.py")
    if not os.path.exists(dh_path):
        console.print(f"[warning]⚠  Headless deploy driver not found at {dh_path}; skipping auto-deploy.[/warning]")
        return None
    spec = importlib.util.spec_from_file_location("deploy_healthcheck", dh_path)
    if spec is None or spec.loader is None:
        console.print(f"[warning]⚠  Could not import headless deploy driver from {dh_path}; skipping auto-deploy.[/warning]")
        return None
    dh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dh)
    return dh


def _headless_deploy(args):
    """Deploy a model straight through the backend API — no browser, no frontend
    JS — rendering stage progress in the terminal and finishing with the
    model's endpoint. The rendering lives in tt_setup/cli/_deploy.py; this
    wrapper only loads the shared ci/deploy_healthcheck.py driver."""
    from tt_setup.cli._deploy import run_headless_deploy

    dh = _load_deploy_driver()
    if dh is None:
        return False
    fe_host, fe_port, _ = get_frontend_config()
    return run_headless_deploy(dh, args, frontend=(fe_host, fe_port))


def _checkout_only_flag(args):
    """The first requested flag that needs a git checkout of tt-studio, or None."""
    checks = (
        ("--dev", args.dev),
        ("--switch", getattr(args, "switch", None)),
        ("--make-rc-branch", getattr(args, "make_rc_branch", None)),
        ("--update-rc-branch", getattr(args, "update_rc_branch", False)),
        ("--merge-rc-branch", getattr(args, "merge_rc_branch", False)),
        ("--check-headers", getattr(args, "check_headers", False)),
        ("--add-headers", getattr(args, "add_headers", False)),
    )
    return next((flag for flag, requested in checks if requested), None)


def _refuse_checkout_only_flag(flag):
    """Explain why `flag` doesn't apply to a pip install. Returns exit code 1."""
    if flag == "--switch":
        lines = [
            "[muted]This TT Studio was installed with pip, so pip manages its version:[/muted]",
            "[info]pipx install tt-studio==X.Y.Z --force[/info]   [muted](or: pip install tt-studio==X.Y.Z)[/muted]",
        ]
    else:
        lines = [
            f"[muted]{flag} works on TT Studio's source code, which needs a git clone:[/muted]",
            "[info]git clone https://github.com/tenstorrent/tt-studio.git && cd tt-studio[/info]",
            f"[info]python run.py {flag}[/info]",
        ]
    console.print(notice_panel(
        f"[bold]⛔ {flag} isn't available in a pip install[/bold]", lines, border_style="error",
    ))
    return 1


def _finish_pip_uninstall():
    """--uninstall in a pip install, after the purge: delete the install folder
    (only when it carries tt-studio's install marker) and say how to remove the
    package itself."""
    root = TT_STUDIO_ROOT
    if install_mode.read_marker(root) is not None:
        os.chdir(os.path.dirname(root))  # don't sit inside the folder being deleted
        shutil.rmtree(root, ignore_errors=True)
        if os.path.exists(root):
            console.print(f"[warning]⚠  Some files in {root} couldn't be removed (a container may have "
                          f"created them as root). Remove them with: sudo rm -rf {root}[/warning]")
        else:
            console.print(f"[success]✓[/success] Removed {root}")
    console.print(notice_panel(
        "[bold]Last step — remove the tt-studio package[/bold]",
        ["[info]pipx uninstall tt-studio[/info]   [muted](or: pip uninstall tt-studio)[/muted]"],
        border_style="accent",
    ))


def _run(args):
    """Orchestrate setup for the parsed arguments."""
    try:
        # A pip install has no git checkout to develop in, switch, or release from.
        if install_mode.is_pip_install():
            flag = _checkout_only_flag(args)
            if flag:
                sys.exit(_refuse_checkout_only_flag(flag))

        if args.help_env:
            print(f"""
{C_TT_ACCENT}{C_BOLD}TT Studio Environment Variables Help{C_RESET}

{C_CYAN}{C_BOLD}Core Configuration:{C_RESET}
{'=' * 80}
  {C_YELLOW}TT_STUDIO_ROOT{C_RESET}                      Root directory of the repository
  {C_YELLOW}HOST_PERSISTENT_STORAGE_VOLUME{C_RESET}      Host path for persistent storage
  {C_YELLOW}INTERNAL_PERSISTENT_STORAGE_VOLUME{C_RESET}  Container path for persistent storage
  {C_YELLOW}BACKEND_API_HOSTNAME{C_RESET}                Backend API hostname

{C_RED}{C_BOLD}Security (Required):{C_RESET}
{'=' * 80}
  {C_YELLOW}JWT_SECRET{C_RESET}                          JWT authentication secret
  {C_YELLOW}DJANGO_SECRET_KEY{C_RESET}                   Django application secret key
  {C_YELLOW}HF_TOKEN{C_RESET}                            Hugging Face API token

{C_YELLOW}{C_BOLD}Optional Services:{C_RESET}
{'=' * 80}
  {C_YELLOW}TAVILY_API_KEY{C_RESET}                      Tavily search API key (optional)
  {C_YELLOW}TT_STUDIO_DISABLE_HF_XET{C_RESET}            Set true to disable Hugging Face Xet
                                      transfer for weight downloads and use
                                      plain HTTPS instead (slower; default off)
  {C_YELLOW}HF_ENDPOINT{C_RESET}                         Hugging Face base URL for the backend's
                                      Hub lookups (https only; default
                                      https://huggingface.co)
  {C_YELLOW}TT_NEWS_FEED_URL{C_RESET}                    News feed for the What's new page (https
                                      JSON Feed); empty turns it off

{C_ORANGE}{C_BOLD}Hardware:{C_RESET}
{'=' * 80}
  {C_YELLOW}IS_QB2{C_RESET}                              Opt-in QB2 (Blackhole QuietBox / P300x2)
                                      verification. Unset/false (default) = off;
                                      true = verify the board via tt-smi at
                                      startup. Set on the tt_qb2_launch release
                                      branch (see CONTRIBUTING.md).

{C_ORANGE}{C_BOLD}Inference Server Artifact (which tt-inference-server build to use):{C_RESET}
{'=' * 80}
  {C_YELLOW}TT_MODEL_SUPPORT_URL{C_RESET}                Model support spec (tt-cli model_support.json)
                                      the catalog syncs from; URL or local path.
                                      Its release_version is the default build
  {C_YELLOW}TT_INFERENCE_ARTIFACT_VERSION{C_RESET}       Pin a release instead (e.g. v0.17.0)
  {C_YELLOW}TT_INFERENCE_ARTIFACT_BRANCH{C_RESET}        Dev override: fetch a branch/SHA instead
                                      of a release
  {C_YELLOW}TT_QB2_LAUNCH_BRANCH{C_RESET}                Artifact branch for the QB2 launch
                                      (branch selection only — hardware is
                                      governed by IS_QB2, not this)
  {C_YELLOW}TT_COMMUNITY_CATALOG_URL{C_RESET}            Verified community bundles (tt-cli
                                      community_catalog.json); URL or local path
  {C_YELLOW}TT_INFERENCE_SERVER_DIR{C_RESET}             Use this tt-inference-server checkout as
                                      is instead of .artifacts/ (ignores the
                                      pins above; never downloaded or upgraded).
                                      Environment only, not .env
  {C_YELLOW}TT_MODEL_MANAGER_PYTHON{C_RESET}             Use this interpreter's tt-model-manager
                                      instead of installing TT_MODEL_MANAGER_REF.
                                      Environment only, not .env

{C_ORANGE}{C_BOLD}Container Images (prebuilt pulls vs local builds):{C_RESET}
{'=' * 80}
  {C_YELLOW}TT_STUDIO_IMAGE_TAG{C_RESET}                 Image tag pinned to this checkout. Written
                                      automatically on every start (release tag,
                                      else sha-<12>, else latest) — no need to
                                      set it by hand.
  {C_YELLOW}TT_STUDIO_IMAGE_REGISTRY{C_RESET}            Registry prefix for the prebuilt images
                                      (default ghcr.io/tenstorrent/tt-studio).
                                      Override for mirrors, air-gapped setups,
                                      or a local test registry. When a pull
                                      fails, run.py builds locally; force that
                                      with --build-images.

{C_CYAN}{C_BOLD}QB2 hardware verification (only when IS_QB2=true):{C_RESET}
{'=' * 80}
  {C_GREEN}tt-smi confirms QB2 (P300x2){C_RESET}        {C_GREEN}✓{C_RESET} proceed — labeled "QuietBox (QB2)"
  {C_YELLOW}tt-smi reports a different board{C_RESET}    {C_YELLOW}⚠{C_RESET} warn (possible misconfig), proceed
  {C_RED}tt-smi installed but unreadable{C_RESET}     {C_RED}⛔{C_RESET} stop — tooling/board needs attention
  {C_YELLOW}tt-smi not installed (not on PATH){C_RESET}  {C_YELLOW}⚠{C_RESET} can't verify, proceed with caution
  {C_WHITE}IS_QB2 unset (default){C_RESET}              ○ check skipped entirely (never blocks)

{C_GREEN}{C_BOLD}Application Modes:{C_RESET}
{'=' * 80}
  {C_YELLOW}VITE_APP_TITLE{C_RESET}                      Application title
  {C_YELLOW}VITE_ENABLE_DEPLOYED{C_RESET}                Enable AI Playground mode (true/false)
  {C_YELLOW}VITE_ENABLE_RAG_ADMIN{C_RESET}               Enable RAG admin interface (true/false)
  {C_YELLOW}RAG_ADMIN_PASSWORD{C_RESET}                  RAG admin password (required if RAG enabled)

{C_BLUE}{C_BOLD}Cloud Models (Only when AI Playground is enabled):{C_RESET}
{'=' * 80}
  {C_YELLOW}CLOUD_CHAT_UI_URL{C_RESET}                   Llama Chat UI endpoint
  {C_YELLOW}CLOUD_CHAT_UI_AUTH_TOKEN{C_RESET}            Llama Chat UI authentication token
  {C_YELLOW}CLOUD_YOLOV4_API_URL{C_RESET}                YOLOv4 API endpoint
  {C_YELLOW}CLOUD_YOLOV4_API_AUTH_TOKEN{C_RESET}         YOLOv4 API authentication token
  {C_YELLOW}CLOUD_SPEECH_RECOGNITION_URL{C_RESET}        Whisper API endpoint
  {C_YELLOW}CLOUD_SPEECH_RECOGNITION_AUTH_TOKEN{C_RESET} Whisper API authentication token
  {C_YELLOW}CLOUD_STABLE_DIFFUSION_URL{C_RESET}          Stable Diffusion API endpoint
  {C_YELLOW}CLOUD_STABLE_DIFFUSION_AUTH_TOKEN{C_RESET}   Stable Diffusion API authentication token

{C_MAGENTA}{C_BOLD}Usage Examples:{C_RESET}
{'=' * 80}
  {C_CYAN}{LAUNCH_CMD}{C_RESET}                        Default setup - minimal prompts, only HF_TOKEN required
  {C_CYAN}{LAUNCH_CMD} --configure-env{C_RESET}        Interactively configure all environment variables
  {C_CYAN}{LAUNCH_CMD} --dev{C_RESET}                  Development mode with defaults
  {C_CYAN}{LAUNCH_CMD} --reconfigure{C_RESET}          Reset preferences and reconfigure
  {C_CYAN}{LAUNCH_CMD} --stop{C_RESET}                 Stop containers only (keeps your data)
  {C_CYAN}{LAUNCH_CMD} --purge-all{C_RESET}            Full teardown (wipe data + config)
  {C_CYAN}{LAUNCH_CMD} --purge-model MODEL{C_RESET}    Uninstall one model (bare flag opens a picker)
  {C_CYAN}{LAUNCH_CMD} --info{C_RESET}                 Re-show the "TT Studio is ready" summary
  {C_CYAN}{LAUNCH_CMD} --logs{C_RESET}                 Stream all container logs (compose logs -f)
  {C_CYAN}{LAUNCH_CMD} --status{C_RESET}               Open the live monitor TUI
  {C_CYAN}{LAUNCH_CMD} --report-bug{C_RESET}           Bundle logs + draft a support email
  {C_CYAN}{LAUNCH_CMD} --install-shortcut{C_RESET}     Add a `tt-studio` shell shortcut
  {C_CYAN}{LAUNCH_CMD} --switch REF{C_RESET}           Switch this checkout to a branch/tag (e.g. an RC), then re-run
  {C_CYAN}{LAUNCH_CMD} --uninstall{C_RESET}            Full teardown + remove the `tt-studio` shell shortcut
  {C_CYAN}{LAUNCH_CMD} --skip-fastapi{C_RESET}         Skip FastAPI server setup
  {C_CYAN}{LAUNCH_CMD} --no-sudo{C_RESET}              Skip sudo usage (may limit functionality)
  {C_CYAN}{LAUNCH_CMD} --check-headers{C_RESET}        Check for missing SPDX license headers
  {C_CYAN}{LAUNCH_CMD} --add-headers{C_RESET}          Add missing SPDX license headers
  {C_CYAN}{LAUNCH_CMD} --make-rc-branch{C_RESET}       Cut a new rc-vX.Y.Z branch from main + open the RC PR (maintainers)
  {C_CYAN}{LAUNCH_CMD} --update-rc-branch{C_RESET}     Cherry-pick new dev commits into the current RC branch (maintainers)
  {C_CYAN}{LAUNCH_CMD} --merge-rc-branch{C_RESET}      Merge the approved RC PR, tag, and publish the release (maintainers)

{'=' * 80}
{C_WHITE}For more information, visit: {C_CYAN}https://github.com/tenstorrent/tt-studio{C_RESET}
        """)
            return
        
        if args.status:
            if getattr(args, "status_json", False):
                # One-shot machine-readable state dump — bypasses the TUI entirely.
                from tt_setup.monitor import run_status_json
                sys.exit(run_status_json())
            from tt_setup.monitor import run_status
            sys.exit(run_status(dev_mode=args.dev))

        if args.logo:
            from tt_setup.logo import run_logo
            sys.exit(run_logo(args.logo))

        if args.info:
            # Re-render the "TT Studio is ready" summary from live probes.
            show_ready_panel(args)
            return

        if args.logs:
            # Stream all container logs. Reuse build_docker_compose_command so the
            # invocation carries --env-file <root>/.env + the -f files — a bare
            # `docker compose logs -f` would emit a wall of "variable is not set"
            # warnings (the vars reach compose only via --env-file, never the shell).
            cmd = build_docker_compose_command(
                dev_mode=args.dev,
                show_hardware_info=False,
                quiet=True,
                include_docker_control=not args.skip_docker_control,
            )
            cmd += ["logs", "-f"]
            try:
                sys.exit(subprocess.run(cmd, cwd=TT_STUDIO_ROOT).returncode)
            except KeyboardInterrupt:
                sys.exit(0)

        if args.report_bug:
            report_bug(args=args, open_browser=not args.no_browser)
            return

        if args.install_shortcut:
            install_shortcut()
            return

        if getattr(args, "switch", None):
            sys.exit(switch_checkout(args.switch))

        if getattr(args, "make_rc_branch", None):
            sys.exit(make_rc_branch(args.make_rc_branch))

        if getattr(args, "update_rc_branch", False):
            sys.exit(update_rc_branch())

        if getattr(args, "merge_rc_branch", False):
            sys.exit(merge_rc_branch())

        # Stopping one model (and resetting its chips) must never fall through
        # to the full-stack teardown either.
        if getattr(args, "stop_model", None):
            from tt_setup.cli._stop_model import stop_models
            sys.exit(stop_models(args))

        # Must dispatch before the cleanup branches: purging one model must
        # never fall through to the full-stack teardown.
        if getattr(args, "purge_model", None):
            sys.exit(purge_models(args))

        # Must dispatch before the generic cleanup branch: --uninstall implies
        # cleanup_all. All-or-nothing — declining the purge prompt keeps the
        # shell shortcut too.
        if getattr(args, "uninstall", False):
            if cleanup_resources(args):
                if install_mode.is_pip_install():
                    _finish_pip_uninstall()
                else:
                    uninstall_shortcut()
            return

        if args.cleanup or args.cleanup_all:
            cleanup_resources(args)
            return
        
        if args.check_headers:
            check_spdx_headers()
            return
        
        if args.fix_docker:
            console.print("[warning]⚠  --fix-docker is deprecated. Start Docker yourself; "
                          "see the troubleshooting links shown when the daemon isn't running.[/warning]")
            success = fix_docker_issues()
            sys.exit(0 if success else 1)
        
        if args.add_headers:
            add_spdx_headers()
            return

        # Fast reject a pinned deploy onto already-busy chips before any stack-up
        # work (no-op on a fresh boot / unreachable backend).
        _preflight_device_availability(args)

        run_start = time.monotonic()

        # Mode/context for the run overview. (AI Playground depends on a var set
        # during Configure, so this shows the locally-known mode.)
        mode_parts = ["Local"]
        if args.dev:
            mode_parts.append("Dev")
        if detect_tt_hardware():
            mode_parts.append("TT Hardware")
        mode = " + ".join(mode_parts)
        branch, cwd, _name = launch_context()

        # Welcome intro: the logo spins once, settles under a typed-in "Welcome
        # to TT Studio", then dissolves. It draws on the alternate screen, so it
        # must run before the sticky stepper installs its scroll region. Any key
        # skips it.
        intro = not args.no_intro and intro_enabled(
            sys.stdout.isatty(), sys.stdin.isatty(), no_clear(), os.environ
        )
        if intro:
            # False when the terminal can't show it (no colour, too small).
            intro = play_intro(context="  ·  ".join(x for x in (branch, cwd) if x))

        # Install the sticky-top stepper FIRST, on an empty screen — this is what
        # keeps it from corrupting (nothing pre-existing for the region to fight).
        # Everything below (banner, steps panel, prompts, build) scrolls beneath it.
        register_setup_phases()

        if intro:
            # The intro already welcomed the user, so the wordmark banner and
            # the steps overview would just repeat it: one quiet line instead.
            line = Text()
            line.append("TT Studio", style="accent.bold")
            for part in (branch, cwd, mode):
                if part:
                    line.append("  ·  ", style="muted")
                    line.append(part, style="muted")
            console.print(line)
            console.print()
        else:
            # Banner prints below the sticky stepper (it skips its own
            # screen-clear when the region is active, since clearing would reset
            # the region).
            display_welcome_banner(dev_mode=args.dev)
            console.print(steps_panel(context=[f"Mode · {mode}"]))

        # Repo moved (or a different clone launched)? Re-point the tt-studio
        # shell shortcut at this checkout. Silent no-op otherwise.
        maybe_repair_shortcut()

        # Build identity for the startup log: git hash, or the pip package version.
        if install_mode.is_pip_install():
            startup_log.header(f"pip:{install_mode.package_version()}")
        else:
            try:
                _git_hash = subprocess.run(
                    ["git", "-C", TT_STUDIO_ROOT, "rev-parse", "--short", "HEAD"],
                    capture_output=True, text=True, check=False,
                ).stdout.strip() or "unknown"
            except Exception:
                _git_hash = "unknown"
            startup_log.header(f"git:{_git_hash}")

        # ── Phase 1 · Checks ─────────────────────────────────────────────────
        ph = begin_phase(1, 5, "Checks")

        # Captured by the tt-smi probe below; surfaced in the ready panel later.
        tt_status, tt_detail, tt_board = None, "", ""
        hardware_label = None  # final "Hardware" row value, computed after the probe

        # Update freshness is itself a check — fold it into this phase.
        ph.set("checking for updates")
        freshness = check_startup_freshness(TT_STUDIO_ROOT, get_env_var, dev_mode=args.dev)
        # QB2 verification is opt-in: IS_QB2 defaults to false, so the strict
        # tt-smi check below only runs when a QB2 machine (or the tt_qb2_launch
        # release branch) sets IS_QB2=true. (Independent of the artifact branch.)
        is_qb2 = _qb2_configured()
        # Hard-stop only on release branches behind origin (feature branches, and
        # anything under --dev, just continue). The actionable warning is printed
        # by startup_checks, which decides this via blocks_startup().
        if freshness.get("tt_studio_blocks_startup"):
            print(f"\n{C_RED}⛔ Stopping: release branch must be in sync with origin.{C_RESET}")
            stop_active_phase()
            startup_log.summary(exit_code=1)
            startup_log.close()
            sys.exit(1)
        # Outdated artifact: flip the flag so the download runs in Services.
        if freshness.get("artifact_behind") and not args.pull_branch:
            args.pull_branch = True

        ph.set("system checks")
        startup_log.step("preflight_checks", "START")
        run_preflight_checks()
        startup_log.step("preflight_checks", "OK")

        # tt-smi health probe. Skips silently when tt-smi isn't on PATH (e.g. a
        # Mac dev box with no TT tooling).
        tt_smi_present = bool(shutil.which("tt-smi"))
        if tt_smi_present:
            ph.set("tt-smi")
            startup_log.step("tt_smi_check", "START")
            tt_status, tt_detail, tt_board = check_tt_smi()
            if tt_status == "ok":
                startup_log.step("tt_smi_check", "OK", f"{tt_detail} [{tt_board or 'unclassified'}]")
            else:
                startup_log.step("tt_smi_check", "WARN", tt_detail)

        # QB2 verification runs only when explicitly configured (IS_QB2=true), and
        # separates two very different failure modes:
        #   • tt-smi IS installed but can't read a healthy device → real red flag;
        #     stop at Checks rather than failing deep in Build/Launch.
        #   • tt-smi is NOT installed → we simply can't verify from the CLI; warn
        #     and proceed with caution instead of blocking (the deploy may still
        #     work, and the user can install tt-smi later).
        # With IS_QB2 unset (the default) both branches are skipped, so a dev
        # laptop / cloud box is never blocked or warned.
        if is_qb2 and tt_smi_present and tt_status != "ok":
            reason = tt_detail or "unreadable output"
            startup_log.step("tt_smi_check", "FAIL", reason)
            stop_active_phase()  # stop the phase spinner without a ✓, before the panel
            console.print(notice_panel(
                "[bold]⛔ This is set up as a QB2, but tt-smi couldn't read its devices[/bold]",
                [f"tt-smi is installed but did not report a working Tenstorrent device ({reason}).",
                 "Your Tenstorrent tooling or board may need attention.",
                 "",
                 f"Fix your TT tooling and re-run [accent]{LAUNCH_CMD}[/accent],",
                 "or set [accent]IS_QB2=false[/accent] in .env if this isn't a QB2 "
                 "(dev laptop, cloud mode, or a different board).",
                 "Support: https://docs.tenstorrent.com/systems/quietbox/quietbox-bh-2/support-bh-2.html"],
                border_style="error"))
            startup_log.summary(exit_code=1)
            startup_log.close()
            sys.exit(1)

        if is_qb2 and not tt_smi_present:
            # Can't verify from the CLI — warn and keep going (don't block setup).
            startup_log.step("tt_smi_check", "WARN", "tt-smi not on PATH — QB2 unverified")
            add_note("[warning]⚠  tt-smi not installed — couldn't verify the QB2; proceeded with caution.[/warning]")
            with ph.pause():
                console.print(notice_panel(
                    "[bold]⚠  Couldn't verify the QB2 — tt-smi isn't installed[/bold]",
                    ["tt-smi isn't on PATH, so the QB2 board couldn't be verified.",
                     "Proceeding with caution — install tt-smi to enable the hardware check,",
                     "or set [accent]IS_QB2=false[/accent] in .env if this isn't a QB2.",
                     "Support: https://docs.tenstorrent.com/systems/quietbox/quietbox-bh-2/support-bh-2.html"],
                    border_style="warning"))

        # Build the Hardware label. The QB2 mismatch check inside resolve_* only
        # makes sense when tt-smi actually ran, so gate it on tt_smi_present — the
        # "not installed" case is already handled above and shouldn't warn twice.
        hardware_label, hw_warning = resolve_hardware_label(
            tt_status, tt_detail, tt_board, is_qb2 and tt_smi_present,
            hw_present=detect_tt_hardware())
        if hw_warning:
            startup_log.step("qb2_check", "WARN", hw_warning)
            add_note(f"[warning]⚠  {hw_warning}[/warning]")
            with ph.pause():
                console.print(notice_panel(
                    "[bold]⚠  QB2 configuration doesn't match the hardware[/bold]",
                    [hw_warning,
                     "Support: https://docs.tenstorrent.com/systems/quietbox/quietbox-bh-2/support-bh-2.html"],
                    border_style="warning"))

        ph.set("Docker")
        startup_log.step("docker_install_check", "START")
        check_docker_installation()
        startup_log.step("docker_install_check", "OK")
        end_phase(ph)

        # ── Phase 2 · Configure ──────────────────────────────────────────────
        ph = begin_phase(2, 5, "Configure")
        ph.set("environment")
        startup_log.step("configure_environment", "START")
        # No outer pause(): HF-access output prints above the pinned stepper
        # (so it stays visible through the long Configure phase), and the
        # individual prompts (ask/confirm/secret) suspend the stepper themselves.
        configure_environment_sequentially(dev_mode=args.dev, force_reconfigure=args.reconfigure, quick_setup=not args.configure_env, reconfigure_inference=args.reconfigure_inference_server, accept_terms=args.accept_terms)
        startup_log.step("configure_environment", "OK")

        # Save quick-setup configuration snapshot to the config store if not in
        # --configure-env mode. Secrets are omitted here — they live in .env.
        if not args.configure_env:
            setup_config = {
                "mode": "quick",
                "setup_timestamp": datetime.now().isoformat(),
                "hf_token_provided": True,
                "tt_studio_mode": True,
                "ai_playground_mode": False,
                "vite_app_title": STOCK_APP_TITLE,
                "vite_enable_deployed": "false",
                "vite_enable_rag_admin": "false"
            }
            save_setup_config(setup_config)

        # Create persistent storage directory
        host_persistent_volume = get_env_var("HOST_PERSISTENT_STORAGE_VOLUME") or os.path.join(TT_STUDIO_ROOT, "tt_studio_persistent_volume")
        ph.set("persistent storage")
        if host_persistent_volume and not os.path.isdir(host_persistent_volume):
            os.makedirs(host_persistent_volume, exist_ok=True)
            # Only set permissions on newly created directory (we own it).
            # Existing subdirectories are handled by Docker via docker-entrypoint.sh.
            try:
                os.chmod(host_persistent_volume, 0o777)
            except (OSError, PermissionError) as e:
                with ph.pause():
                    console.print(f"[warning]⚠️  Could not set permissions on persistent volume: {e}[/warning]")
                    console.print("[muted]   Docker containers will handle permissions via docker-entrypoint.sh[/muted]")

        # Create Docker network. Suspend the phase spinner: this may prompt for a
        # sudo password and prints its own status/errors.
        ph.set("Docker network")
        ph.suspend()
        has_docker_access = check_docker_access()
        if not has_docker_access:
            print(f"{C_YELLOW}⚠️  Docker permission issue detected - will use sudo for Docker commands (password may be required){C_RESET}")

        try:
            # For network ls, we need to capture output to check if network exists
            # First try without sudo to check if we can access Docker
            result = subprocess.run(["docker", "network", "ls"], capture_output=True, text=True, check=False)

            if result.returncode != 0 and "permission denied" in result.stderr.lower():
                # Permission denied, try with sudo (without capturing output for password prompt)
                print(f"{C_YELLOW}⚠️  Permission denied, using sudo (you may be prompted for password)...{C_RESET}")
                # First authenticate with a simple sudo command
                subprocess.run(["sudo", "-v"], check=False)
                # Now run the network ls command with sudo and capture output
                result = subprocess.run(["sudo", "docker", "network", "ls"], capture_output=True, text=True, check=True)
            elif result.returncode != 0:
                raise subprocess.CalledProcessError(result.returncode, ["docker", "network", "ls"], result.stdout, result.stderr)

            if "tt_studio_network" not in result.stdout:
                try:
                    if has_docker_access:
                        result = subprocess.run(["docker", "network", "create", "tt_studio_network"],
                                              capture_output=True, text=True, check=True)
                    else:
                        result = subprocess.run(["sudo", "docker", "network", "create", "tt_studio_network"],
                                              capture_output=True, text=True, check=True)
                except subprocess.CalledProcessError as e:
                    error_output = e.stderr.lower() if e.stderr else ""
                    print(f"{C_RED}⛔ Error: Failed to create Docker network.{C_RESET}")

                    if "cannot connect" in error_output or "connection refused" in error_output:
                        print(f"{C_YELLOW}   Docker is installed but its daemon isn't running. Start Docker, then re-run.{C_RESET}")
                        print(f"{C_CYAN}   Docker Desktop: https://docs.docker.com/desktop/{C_RESET}")
                    else:
                        print(f"{C_YELLOW}Docker network creation failed: {e.stderr if e.stderr else 'Unknown error'}{C_RESET}")
                        print(f"{C_YELLOW}Please check your Docker installation and try again.{C_RESET}")

                    sys.exit(1)
            else:
                pass  # Network already exists
        except subprocess.CalledProcessError as e:
            error_output = e.stderr.lower() if e.stderr else ""
            print(f"{C_RED}⛔ Error: Failed to list Docker networks.{C_RESET}")

            if "cannot connect" in error_output or "connection refused" in error_output:
                print(f"{C_YELLOW}   Docker is installed but its daemon isn't running. Start Docker, then re-run.{C_RESET}")
                print(f"{C_CYAN}   Docker Desktop: https://docs.docker.com/desktop/{C_RESET}")
            else:
                print(f"{C_YELLOW}Docker network listing failed: {e.stderr if e.stderr else 'Unknown error'}{C_RESET}")
                print(f"{C_YELLOW}Please check your Docker installation and try again.{C_RESET}")

            sys.exit(1)
        ph.resume()

        # Ensure frontend dependencies are installed (may prompt for npm install)
        ph.set("frontend dependencies")
        ph.suspend()
        ensure_frontend_dependencies(force_prompt=args.reconfigure, quick_setup=not args.configure_env)

        # The rest of Set up (ports, permission fixes, services, artifact) is
        # interactive / sudo-prone and prints its own status — keep the spinner
        # suspended through it. The phase still collapses to one ✓ line at the end.
        ph.set("ports & permissions")
        # (spinner stays suspended from the frontend-deps step above)

        # Only one TT Studio can be booted per machine — the containers share
        # names, host ports, and the Docker network — so a stack started from a
        # different checkout must be stopped explicitly rather than letting
        # compose silently recreate or collide with its containers. Runs before
        # the backend-port resolution below, so any TT Studio backend still
        # holding a port after this point is our own (a normal restart).
        foreign_stacks = detect_foreign_tt_studio_stacks()
        if foreign_stacks:
            checkouts = [os.path.dirname(wd) or wd for wd in foreign_stacks]
            console.print(notice_panel(
                "[warning]Another TT Studio is already running[/warning]",
                ["It was started from:"]
                + [f"  [bold]{c}[/bold]" for c in checkouts]
                + ["",
                   "Only one TT Studio can run on a machine at a time — the",
                   "containers share names, host ports, and the Docker network."],
                border_style="warning",
            ))
            if sys.stdin.isatty() and confirm(
                    "Stop that TT Studio and start this one instead?", default=False):
                for wd in foreign_stacks:
                    if not stop_tt_studio_stack(wd):
                        console.print(
                            f"[error]⛔ Could not stop the TT Studio running from "
                            f"{os.path.dirname(wd) or wd}. Stop it there with "
                            f"[bold]{LAUNCH_CMD} --stop[/bold], then re-run.[/error]")
                        sys.exit(1)
                console.print("[success]✓ Stopped the other TT Studio[/success]")
            else:
                console.print(
                    f"[info]Stop it with [bold]{LAUNCH_CMD} --stop[/bold] in that "
                    "checkout (or use TT Studio from there), then re-run.[/info]")
                sys.exit(1)

        # Check if all required ports are available

        # Backend host port: keep the configured port (default 8000) when it is
        # free or held by our own backend container; when another process holds
        # it, bump to the next free port instead of failing startup. The chosen
        # port is persisted to .env so every later compose invocation (--stop,
        # --logs, restarts) resolves the same mapping.
        configured_backend_port = get_backend_port()
        backend_port, backend_port_changed = resolve_backend_port(configured_backend_port)
        if backend_port_changed:
            write_env_var("BACKEND_PORT", str(backend_port))
            os.environ["BACKEND_PORT"] = str(backend_port)
            console.print(
                f"[warning]⚠️  Port {configured_backend_port} (Backend API) is in use — "
                f"the backend will be published on port {backend_port} instead.[/warning]"
            )

        # Define ports based on mode
        required_ports = [
            (3000, "Frontend"),
            (backend_port, "Backend API"),
            (8080, "Agent Service"),
            (8111, "ChromaDB"),
        ]

        ports_ok, failed_ports = check_and_free_ports(required_ports, no_sudo=args.no_sudo)

        if not ports_ok:
            print(f"\n{C_RED}{C_BOLD}❌ ERROR: The following ports are not available:{C_RESET}")
            print()
            for port, service_name in failed_ports:
                print(f"  {C_RED}• Port {port} - {service_name}{C_RESET}")
            print()
            print(f"{C_YELLOW}These ports are required for TT Studio to run.{C_RESET}")
            print()
            print(f"{C_CYAN}{C_BOLD}To resolve this issue:{C_RESET}")
            print(f"  1. Find processes using these ports:")
            for port, _ in failed_ports:
                print(f"     {C_WHITE}lsof -i :{port}{C_RESET}")
            print()
            print(f"  2. Stop the processes manually:")
            print(f"     {C_WHITE}kill -9 <PID>{C_RESET}")
            print()
            print(f"  3. Or run with sudo to automatically free ports:")
            print(f"     {C_WHITE}{LAUNCH_CMD}{C_RESET} (without --no-sudo)")
            print()
            sys.exit(1)

        # Ensure workflow_logs directory exists with correct permissions before Docker mounts it
        # This prevents Docker from creating it as root (which causes permission issues)
        workflow_logs_dir = os.path.join(INFERENCE_ARTIFACT_DIR, "workflow_logs")
        if not os.path.exists(workflow_logs_dir):
            try:
                os.makedirs(workflow_logs_dir, mode=0o755, exist_ok=True)
            except Exception as e:
                print(f"{C_YELLOW}⚠️  Could not create workflow_logs directory: {e}{C_RESET}")
        elif not EXTERNAL_INFERENCE_ARTIFACT_DIR:  # someone else's copy is not ours to chown
            # Ensure existing directory has correct permissions (Unix/Linux only)
            if OS_NAME != "Windows":
                current_stat = os.stat(workflow_logs_dir)
                current_uid = current_stat.st_uid
                current_user_uid = os.getuid()
                if current_uid != current_user_uid and current_uid == 0:  # Owned by root
                    print(f"{C_YELLOW}⚠️  The workflow_logs directory is owned by root:{C_RESET}")
                    print(f"   {C_WHITE}{workflow_logs_dir}{C_RESET}")
                    print()
                    print(f"{C_YELLOW}This was likely created by Docker and will prevent deployment logs from being written.{C_RESET}")
                    print(f"{C_YELLOW}TT Studio needs to run the following command to fix it:{C_RESET}")
                    print(f"   {C_WHITE}sudo chown -R $USER:$USER {workflow_logs_dir}{C_RESET}")
                    print()
                    allow = confirm("Allow TT Studio to run this automatically?", default=False)
                    print()
                    if allow:
                        try:
                            import subprocess as _sp
                            _sp.run(
                                ["sudo", "chown", "-R", f"{current_user_uid}:{os.getgid()}", workflow_logs_dir],
                                check=True,
                            )
                            print(f"{C_GREEN}✅ Fixed workflow_logs directory ownership{C_RESET}")
                        except Exception as e:
                            print(f"{C_RED}⛔ sudo chown failed: {e}{C_RESET}")
                            print(f"{C_YELLOW}Please run the command above manually and restart TT Studio.{C_RESET}")
                            sys.exit(1)
                    else:
                        print(f"{C_YELLOW}Please run the following command and restart TT Studio:{C_RESET}")
                        print(f"   {C_WHITE}sudo chown -R $USER:$USER {workflow_logs_dir}{C_RESET}")
                        print()
                        sys.exit(1)

        # Ensure model_run_logs/ exists and is owned by the invoking user before
        # inference-api writes per-deployment log files into it. If a prior
        # sudo'd process created this dir, writes from the non-root uvicorn
        # process will fail with EACCES (see inference-api/api.py:get_model_run_logs_dir).
        model_run_logs_dir = MODEL_RUN_LOGS_DIR
        if not os.path.exists(model_run_logs_dir):
            try:
                os.makedirs(model_run_logs_dir, mode=0o755, exist_ok=True)
            except Exception as e:
                print(f"{C_YELLOW}⚠️  Could not create model_run_logs directory: {e}{C_RESET}")
        elif OS_NAME != "Windows":
            current_user_uid = os.getuid()
            if os.stat(model_run_logs_dir).st_uid != current_user_uid:
                print(f"{C_YELLOW}⚠️  model_run_logs directory is owned by another user, fixing permissions...{C_RESET}")
                try:
                    os.chown(model_run_logs_dir, current_user_uid, os.getgid())
                    print(f"{C_GREEN}✅ Fixed model_run_logs directory ownership{C_RESET}")
                except (OSError, PermissionError) as e:
                    print(f"{C_RED}⛔ Could not fix model_run_logs permissions: {e}{C_RESET}")
                    print(f"{C_YELLOW}Please run the following in another terminal, then press Enter:{C_RESET}")
                    print(f"   {C_WHITE}sudo chown -R $USER:$USER {model_run_logs_dir}{C_RESET}")
                    input("Press Enter once you've run the command above to continue...")

        end_phase(ph)  # ── end Phase 2 · Configure

        # ── Phase 3 · Services ───────────────────────────────────────────────
        # Each sub-operation collapses to a calm "✓ <op>  Ns" step line; its
        # chatter is captured to startup.log. (sudo prompts go to the tty and are
        # not captured, so they still show.)
        ph = begin_phase(3, 5, "Services")

        # Docker Control is started by the Compose profile during Phase 4.
        # Remove a host-side service left by older releases before Compose
        # brings up its private, non-published replacement.
        if not args.skip_docker_control:
            cleanup_docker_control_service(no_sudo=args.no_sudo)

        # Pre-create its mounted log so the container can append without
        # leaving a root-owned file behind on the host.
        if not args.skip_docker_control:
            try:
                os.makedirs(os.path.dirname(DOCKER_CONTROL_LOG_FILE), exist_ok=True)
                with open(DOCKER_CONTROL_LOG_FILE, "a"):
                    pass
            except OSError as exc:
                console.print(f"[warning]Could not prepare Docker Control log: {exc}[/warning]")
            startup_log.step("docker_control_service", "COMPOSE")
        else:
            startup_log.step("docker_control_service", "SKIP", "--skip-docker-control")
            console.print("[warning]⚠️  Skipping Docker Control Service setup (--skip-docker-control flag used)[/warning]")

        # Check if AI Playground mode is enabled
        is_deployed_mode = parse_boolean_env(get_env_var("VITE_ENABLE_DEPLOYED"))

        # Check and download TT Inference Server artifact BEFORE building containers
        # so any version/branch changes are visible to the user early and failures stop startup immediately
        if not args.skip_fastapi and not is_deployed_mode:
            startup_log.step("fastapi_server", "START")
            original_dir = os.getcwd()
            try:
                ph.set("TT Inference Server")
                # The fetched spec is only cached once its artifact is installed, so the
                # model list and the artifact version always match.
                spec = fetch_model_support()
                target_version = default_artifact_version(spec)
                target_installed = setup_artifact_with_fallback(target_version, pull_branch=args.pull_branch)
                if spec and target_installed:
                    save_model_support(spec)
                if show_detail():
                    console.print(f"[muted]{describe_list_source()}[/muted]")
                if target_installed is None:
                    startup_log.step("fastapi_server", "FAIL", "inference server setup failed")
                    console.print("[error]⛔ Cannot start TT Studio: TT Inference Server setup failed. Exiting.[/error]")
                    startup_log.summary(exit_code=1)
                    startup_log.close()
                    sys.exit(1)

                # Rebuilt every run; unchanged content isn't rewritten.
                with step("Syncing model catalog", spinner=True):
                    synced = _sync_model_catalog()
                if not synced and not catalog_matches_artifact():
                    startup_log.step("fastapi_server", "FAIL", "model catalog sync failed")
                    console.print(
                        "[error]⛔ Cannot start TT Studio: the model catalog couldn't be synced with the "
                        "installed TT Inference Server. Re-run with -v for details.[/error]"
                    )
                    startup_log.summary(exit_code=1)
                    startup_log.close()
                    sys.exit(1)

                # Community-model path. Non-fatal by design: without it the backend
                # simply doesn't offer community models, and inference-server
                # deploys are unaffected.
                with step("tt-model-manager artifact", spinner=True) as handle:
                    if not setup_tt_model_manager():
                        handle.fail()
                # Shown in the ready panel, and kept for --info.
                record_artifact_sources()
                refresh_community_catalog()
                enrich_community_catalog()
                if show_detail():
                    console.print(f"[muted]{describe_community_source()}[/muted]")
            finally:
                os.chdir(original_dir)
        elif args.skip_fastapi:
            startup_log.step("fastapi_server", "SKIP", "--skip-fastapi")
            console.print("[warning]⚠️  Skipping TT Inference Server setup (--skip-fastapi)[/warning]")
        elif is_deployed_mode:
            startup_log.step("fastapi_server", "SKIP", "AI Playground mode")
            console.print("[muted]AI Playground mode — using cloud models; local inference server not needed[/muted]")

        # Pre-create the host dirs docker-compose.yml bind-mounts, before compose up.
        # Docker creates a missing bind-mount path itself, as root, which then blocks
        # the FastAPI server (running as the current user) from writing there on the
        # first deploy. Creating them first keeps them owned by the current user.
        for _mount_dir in [
            os.path.join(INFERENCE_ARTIFACT_DIR, "workflow_logs"),
            os.path.join(INFERENCE_ARTIFACT_DIR, "workflow_logs", "run_logs"),
            # Per-model artifact refs (e.g. Qwen3.5-9B) are downloaded here by the
            # FastAPI server at deploy time, and bind-mounted read-only so the UI can
            # stream their workflow logs. Without this, Docker wins the race and the
            # ref download fails with EACCES before the model ever reaches hardware.
            os.path.join(TT_STUDIO_ROOT, ".artifacts", "refs"),
        ]:
            if EXTERNAL_INFERENCE_ARTIFACT_DIR and _mount_dir.startswith(EXTERNAL_INFERENCE_ARTIFACT_DIR + os.sep):
                # Not ours to chown; the mount only needs it to exist.
                try:
                    os.makedirs(_mount_dir, exist_ok=True)
                except OSError as e:
                    console.print(f"[warning]⚠️  Could not create {_mount_dir}: {e}[/warning]")
                continue
            try:
                os.makedirs(_mount_dir, exist_ok=True)
            except PermissionError:
                subprocess.run(["sudo", "chown", f"{os.getuid()}:{os.getgid()}", _mount_dir], check=False)
                os.makedirs(_mount_dir, exist_ok=True)
            # An earlier run may have let Docker create it first. makedirs(exist_ok=True)
            # accepts an existing root-owned dir silently, so repair ownership explicitly
            # rather than leaving a directory we cannot write to.
            if not os.access(_mount_dir, os.W_OK):
                subprocess.run(
                    ["sudo", "chown", "-R", f"{os.getuid()}:{os.getgid()}", _mount_dir],
                    check=False,
                )

        # Stamp the frontend build with the current git version (official tag or
        # branch name) so the footer shows what's actually running.
        set_app_version_env()

        end_phase(ph)  # ── end Phase 3 · Services

        # ── Phase 4 · Pull or Build ──────────────────────────────────────────
        # Prefer the prebuilt images CI published for this exact checkout; any
        # pull that can't succeed (unpublished sha, offline, custom config)
        # falls back to the compose build: contexts — never a hard failure.
        # Resolved BEFORE the phase opens so the phase is named for what it will
        # actually do — a phase titled "Build" while it pulls is a lie the user
        # has to decode (the count stays 5, only the word changes).
        image_tag = get_env_var("TT_STUDIO_IMAGE_TAG", "latest")
        image_registry = get_env_var("TT_STUDIO_IMAGE_REGISTRY", DEFAULT_IMAGE_REGISTRY)
        frontend_drift = frontend_config_drift(get_env_var)
        image_src, build_reason = decide_image_source(
            build_images=args.build_images,
            worktree_dirty=is_worktree_dirty(),
            dev_mode=args.dev,
            frontend_stock=not frontend_drift,
        )

        ph = begin_phase(4, 5, "Pull" if image_src == "pull" else "Build")
        startup_log.step("docker_compose_up", "START")

        # Check Docker access to determine if sudo is needed
        has_docker_access = check_docker_access()
        use_sudo = not has_docker_access
        prepare_docker_socket_path()

        # An explicit skip must also remove a Docker Control container left by
        # an earlier normal launch. Otherwise the skipped stack would still
        # retain Docker-management capability through that old container.
        if args.skip_docker_control:
            with step("Removing Docker Control", spinner=False) as s:
                if remove_docker_control_container(dev_mode=args.dev, use_sudo=use_sudo):
                    s.detail("removed")
                else:
                    s.skip("not running")

        # Set up the Docker Compose command (quiet — build progress folds into
        # the checklist's Build row, not a separate display).
        docker_compose_cmd = build_docker_compose_command(
            dev_mode=args.dev,
            quiet=True,
            include_docker_control=not args.skip_docker_control,
        )
        app_dir = os.path.join(TT_STUDIO_ROOT, "app")
        use_pulled = False
        if image_src == "pull":
            ph.set(f"pulling prebuilt images ({image_tag})")
            startup_log.step("image_pull", "START", image_tag)
            pull_cmd = docker_compose_cmd + ["pull"]
            if use_sudo:
                pull_cmd = [
                    "sudo", "env",
                    f"TT_STUDIO_UID={os.environ['TT_STUDIO_UID']}",
                    f"TT_STUDIO_GID={os.environ['TT_STUDIO_GID']}",
                    *pull_cmd,
                ]
            pull_rc, _pull_output = run_docker_compose_with_progress(
                pull_cmd, cwd=app_dir, dev_mode=args.dev,
            )
            if pull_rc == 0:
                use_pulled = True
                startup_log.step("image_pull", "OK", image_tag)
            else:
                # A pull that can't succeed is routine (unpublished branch,
                # offline, private registry) — say why in one line and carry on
                # with whatever is already here, or a local build.
                fail_kind = classify_pull_failure(_pull_output)
                use_pulled = images_present_locally(
                    required_image_refs(
                        args.dev,
                        image_registry,
                        image_tag,
                        include_docker_control=not args.skip_docker_control,
                    ),
                    use_sudo=use_sudo,
                )
                startup_log.step("image_pull", "CACHED" if use_pulled else "FALLBACK",
                                 f"{fail_kind} exit={pull_rc}")
                if not use_pulled:
                    rename_phase(4, "Build")
                note, hint = describe_pull_fallback(fail_kind, image_tag, use_pulled)
                build_note(note)
                if hint:
                    build_note(hint, marker="")
        else:
            startup_log.step("image_pull", "SKIP", build_reason)
            build_note(f"Building images locally · {build_reason}")
            if build_reason == BUILD_REASON_FRONTEND:
                # Name the setting: "custom frontend settings" alone leaves the
                # reader guessing which of their vars costs them the pull.
                build_note(f"{', '.join(frontend_drift)} differs from the published build — "
                           f"match .env.default to pull instead", marker="")

        ph.set("starting containers" if use_pulled else "building containers")
        docker_compose_cmd.extend(
            ["up", "-d", "--no-build"] if use_pulled else ["up", "--build", "-d"]
        )

        # Stream the build; per-service events fold into the active Build row.
        if use_sudo:
            compose_cmd = [
                "sudo", "env",
                f"TT_STUDIO_UID={os.environ['TT_STUDIO_UID']}",
                f"TT_STUDIO_GID={os.environ['TT_STUDIO_GID']}",
                *([f"TT_INFERENCE_SERVER_DIR={EXTERNAL_INFERENCE_ARTIFACT_DIR}"]
                  if EXTERNAL_INFERENCE_ARTIFACT_DIR else []),
                *docker_compose_cmd,
            ]
        else:
            compose_cmd = docker_compose_cmd
        returncode, full_output = run_docker_compose_with_progress(
            compose_cmd,
            cwd=app_dir,
            dev_mode=args.dev,
        )

        # Result diagnostics/summary print outside the live region — suspend it first.
        ph.suspend()
        if not handle_docker_compose_result(returncode, full_output, use_sudo=use_sudo):
            startup_log.step("docker_compose_up", "FAIL", f"exit={returncode}")
            ph.fail()
            stop_active_phase()
            startup_log.summary(exit_code=1)
            startup_log.close()
            sys.exit(1)

        startup_log.step("docker_compose_up", "OK")
        end_phase(ph)  # ── end Phase 4 · Build

        # ── Phase 5 · Launch ─────────────────────────────────────────────────
        # Each sub-operation collapses to a calm "✓ <op>  Ns" step line.
        ph = begin_phase(5, 5, "Launch")
        if not args.skip_fastapi and not is_deployed_mode:
            original_dir = os.getcwd()
            try:
                with step("Inference-server environment", spinner=True) as s:
                    env_ok = setup_fastapi_environment()
                    if not env_ok:
                        s.fail()
                if not env_ok:
                    startup_log.step("fastapi_server", "FAIL", "environment setup failed")
                    console.print("[error]⛔ Cannot start TT Studio: inference server environment setup failed. Exiting.[/error]")
                    suggest_pip_fixes()
                    startup_log.summary(exit_code=1)
                    startup_log.close()
                    sys.exit(1)

                with step("Starting inference server", spinner=True) as s:
                    fastapi_ok = start_fastapi_server(no_sudo=args.no_sudo, dev_mode=args.dev)
                    if not fastapi_ok:
                        s.fail()
                if not fastapi_ok:
                    startup_log.step("fastapi_server", "FAIL", f"see {MODEL_RUN_LOG_FILE}")
                    report_service_failure(
                        "Inference server", MODEL_RUN_LOG_FILE, port=8001,
                        consequence="TT Studio can't start without it — stopping here.",
                    )
                    startup_log.summary(exit_code=1)
                    startup_log.close()
                    sys.exit(1)
                startup_log.step("fastapi_server", "OK")
            finally:
                os.chdir(original_dir)

        end_phase(ph)  # ── end Phase 5 · Launch
        end_run()  # clear the pinned checklist; the ready panel follows

        # Ready summary — same panel re-viewable later via `python run.py --info`.
        show_ready_panel(args, run_start=run_start, hardware_label=hardware_label,
                         is_deployed_mode=is_deployed_mode)

        # Machine-readable counterpart of the ready panel (--json-events).
        ready_urls = {"app": "http://localhost:3000"}
        if not args.skip_fastapi and not is_deployed_mode:
            ready_urls["fastapi"] = "http://localhost:8001"
        if not args.skip_docker_control:
            ready_urls["docker_control"] = "http://localhost:8002"
        events.emit_ready(urls=ready_urls,
                          hardware=hardware_label or "No accelerator (remote/cloud mode)")

        # Recap actionable notes (HF-access blocks, warnings) that per-phase
        # collapse cleared from the scroll, so they're easy to get back. Full
        # per-step detail lives in the startup log.
        notes = get_notes()
        if notes:
            console.print(notice_panel(
                "[bold]⚠  Needs attention[/bold]",
                notes + ["", f"[muted]Full detail · {STARTUP_LOG_FILE}[/muted]"],
                border_style="warning",
            ))
            console.print()

        startup_log.step("startup_complete", "OK")
        startup_log.summary(exit_code=0)
        startup_log.close()

        # First-run, one-time offer to add the `tt-studio` shell shortcut (only
        # when interactive and not already set up).
        maybe_offer_shortcut(args)

        # Wait for services if requested
        if args.wait_for_services:
            with step("Waiting for services") as s:
                if not wait_for_all_services(
                    skip_fastapi=args.skip_fastapi,
                    is_deployed_mode=is_deployed_mode,
                    skip_docker_control=args.skip_docker_control,
                ):
                    s.fail()
            if s.failed:
                print(f"\n{C_RED}⛔ Not all services became healthy{C_RESET}")
                print(f"{C_CYAN}   Review logs above. Try: {LAUNCH_CMD} --stop && {LAUNCH_CMD}{C_RESET}")
                sys.exit(1)
        
        
        # Model auto-deploy has two modes. Terminal (default): drive the backend
        # deploy API from here, render progress in the terminal, and never open a
        # browser — the terminal is the UI for that run. --browser: open the web
        # UI with ?auto-deploy= and let it perform the deploy.
        from tt_setup.cli._deploy import deploy_mode, should_open_browser

        mode = deploy_mode(args)
        device_id_val = getattr(args, "device_id", None)
        browser_deploy = mode == "browser"
        headless_deploy = mode == "terminal"

        host, port, timeout = get_frontend_config()
        if should_open_browser(args):
            # UI-driven deploy passes the model so the web UI performs the deploy.
            browser_model = args.auto_deploy if browser_deploy else None
            if not wait_for_frontend_and_open_browser(host, port, timeout, browser_model, device_id=device_id_val):
                print(f"\n{C_YELLOW}⚠️  Could not reach frontend at http://{host}:{port}{C_RESET}")
                print(f"{C_CYAN}💡 Run: {C_WHITE}{LAUNCH_CMD} --stop && {LAUNCH_CMD}{C_RESET}")
        elif not headless_deploy:
            auto_deploy_param = _auto_deploy_query(args.auto_deploy, device_id_val) if browser_deploy else ""
            print(f"{C_BLUE}🌐 Automatic browser opening disabled. Access TT-Studio at: {C_CYAN}http://{host}:{port}{auto_deploy_param}{C_RESET}")

        if headless_deploy:
            if getattr(args, "headless", False) and show_detail():
                console.print("[muted]--headless is now the default; pass --browser to deploy through the web UI instead.[/muted]")
            _headless_deploy(args)
        
        # If in dev mode, show logs similar to startup.sh
        if args.dev:
            print(f"\n{C_YELLOW}📜 Tailing logs in development mode. Press Ctrl+C to stop.{C_RESET}")
            
            # Build the same Docker Compose command for logs
            docker_logs_cmd = build_docker_compose_command(
                dev_mode=args.dev,
                include_docker_control=not args.skip_docker_control,
            )
            docker_logs_cmd.extend(["logs", "-f"])
            
            # Start Docker Compose logs in background
            docker_logs_process = subprocess.Popen(
                docker_logs_cmd,
                cwd=os.path.join(TT_STUDIO_ROOT, "app")
            )
            
            # Also check for model run logs
            model_run_logs_process = None
            if not args.skip_fastapi and not is_deployed_mode and os.path.exists(MODEL_RUN_LOG_FILE):
                model_run_logs_process = subprocess.Popen(["tail", "-f", MODEL_RUN_LOG_FILE])
            
            try:
                # Wait for Ctrl+C
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                print(f"\n{C_YELLOW}📜 Stopping log tailing...{C_RESET}")
            finally:
                # Clean up processes
                if docker_logs_process:
                    docker_logs_process.terminate()
                if model_run_logs_process:
                    model_run_logs_process.terminate()

    except SystemExit:
        # A phase step called sys.exit() — stop any live phase spinner so it
        # doesn't corrupt the terminal on the way out, then exit as intended.
        stop_active_phase()
        raise
    except KeyboardInterrupt:
        stop_active_phase()
        startup_log.step("interrupted", "FAIL", "Ctrl+C")
        startup_log.summary(exit_code=130)
        startup_log.close()

        # Build the original command with flags for the resume hint.
        original_cmd = LAUNCH_CMD
        if 'args' in locals():
            if args.dev:
                original_cmd += " --dev"
            if args.skip_fastapi:
                original_cmd += " --skip-fastapi"
            if args.no_sudo:
                original_cmd += " --no-sudo"

        console.print(notice_panel(
            "[bold]🛑 Setup interrupted (Ctrl+C)[/bold]",
            [
                f"[muted]Resume     →[/muted]  {original_cmd}",
                f"[muted]Clean up   →[/muted]  {LAUNCH_CMD} --stop",
                f"[muted]Help       →[/muted]  {LAUNCH_CMD} --help",
            ],
            border_style="warning",
        ))
        sys.exit(130)
    except Exception as e:
        stop_active_phase()
        console.print(f"\n[error]❌ An unexpected error occurred: {type(e).__name__}[/error]")
        console.print(f"   {e}", style="error", markup=False)

        console.print("\n[warning]Full error details:[/warning]")
        # Rich-rendered traceback (syntax-highlighted, locals on the failing frame).
        console.print_exception(show_locals=False)

        startup_log.step("unhandled_exception", "FAIL", f"{type(e).__name__}: {e}")
        startup_log.summary(exit_code=1)
        startup_log.close()

        console.print(notice_panel(
            "[bold]💡 Next steps[/bold]",
            [
                "[muted]Check the error details above[/muted]",
                f"[muted]Startup log →[/muted]  {STARTUP_LOG_FILE}",
                f"[muted]Help        →[/muted]  {LAUNCH_CMD} --help",
                f"[muted]Clean up    →[/muted]  {LAUNCH_CMD} --stop",
                f"[muted]Report bug  →[/muted]  {LAUNCH_CMD} --report-bug",
            ],
            border_style="error",
        ))

        # Offer to package logs + a pre-filled support-email draft right now,
        # mirroring the web UI's Report Bug button. Guard the prompt: a Ctrl+C
        # here should exit cleanly rather than surface a second traceback.
        try:
            if confirm("Generate a diagnostics bundle to report this bug now?", default=False):
                report_bug(exc=e, args=args, open_browser=not args.no_browser)
        except (KeyboardInterrupt, EOFError):
            pass

        sys.exit(1)
