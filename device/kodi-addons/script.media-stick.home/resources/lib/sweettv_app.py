"""SWEET.TV app window: Netflix-style TV UI with 7-section left rail, hero banner, 4x2 card grid, and modals."""
from datetime import date
import json
import os
import sys
import threading
import time

import xbmc
import xbmcgui

LIB_DIR = "/usr/local/lib/media-stick"
if os.path.isdir(LIB_DIR) and LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

try:
    import mediastick_ui_context  # noqa: E402
    import panel_ui_context  # noqa: E402
except ImportError:
    mediastick_ui_context = None
    panel_ui_context = None

import mediastick_resume as mr
from resources.lib import page_cache, quick_resume, single_instance, sweettv_data as data, sweettv_demo, \
    sweettv_files as files, sweettv_items as items, sweettv_pages as pages, sweettv_play as play, \
    sweettv_sections as sections, sweettv_state as saved, sweettv_text as words, ui
from resources.lib.sweettv_find import Find
from resources.lib.sweettv_guide import GUIDE, GUIDE_BUTTON, MODAL_TABS, SHOW_EPISODES, Guide
from resources.lib.sweettv_jump import DigitJump
from resources.lib.sweettv_shelf import ACTION_CHIPS, CHIP_LOCAL_DELAY, CHIP_REMOTE_DELAY, CHIPS, PAGE_SIZE, Shelf
from resources.lib.sweettv_writer import StateWriter

XML = "script-media-stick-sweettv.xml"
MENU, ROW, WIDE_ROW, ACTIONS, RESUME = 100, 200, 201, 209, 210
WIDE_SECTIONS = frozenset(("continue", "favourites", "channels"))
BTN_ALT, BTN_FAV = 211, 213
SIGNIN_BUTTON, RETRY = 300, 301
PAGE_SEARCH, HERO_GUIDE = 415, 416
HERO_PLAY, HERO_ALT, HERO_FAV = 417, 418, 420
ACTION_MOVE_LEFT, ACTION_MOVE_RIGHT, ACTION_MOVE_UP, ACTION_MOVE_DOWN, ACTION_CONTEXT_MENU = 1, 2, 3, 4, 117
MENU_DELAY = 0.12
AUTOPLAY_SECONDS = 5
RETURN_GRACE = 2
RUNNING = "media-stick.sweettv"
DEMO_LOGOS = os.path.join(ui.ADDON_PATH, "resources", "media", "demo")
STALE_NOTICE = "The channel list is out of date. Refreshing…"

PREVIEW_DELAY = 1.0
_PREVIEW_FOCUS = (WIDE_ROW, HERO_PLAY, HERO_ALT, HERO_GUIDE, HERO_FAV)
_UNSET = object()
_UI_CMD_METHOD = "Other.mediastick.ui_cmd"
_MonitorBase = getattr(xbmc, "Monitor", object)
_DEMO_ITEM_CAP = 25


def _search_hint(section: str) -> str:
    """Build localized contextual search hint for the Phone Touch Bar."""
    sec_title = words.section_title(section) if section and section != "search" else "SWEET.TV"
    if words.LANG == "ru":
        return f"Поиск в {sec_title}"
    if words.LANG == "uk":
        return f"Пошук у {sec_title}"
    return words.page_search_prompt(section) if section else "Search in SWEET.TV"


def _demo_episodes(rows) -> list:
    cap = mediastick_ui_context.MAX_DEMO_ITEMS if mediastick_ui_context else _DEMO_ITEM_CAP
    out = []
    for idx, ep in enumerate(list(rows or ())[:cap]):
        if not isinstance(ep, dict):
            continue
        title = str(ep.get("title") or "").strip()
        try:
            num = int(ep.get("number") or 0)
        except (TypeError, ValueError):
            num = 0
        if not title:
            title = words.tr("{n} episode").format(n=num or (idx + 1))
        entry = {
            "id": str(ep.get("episode_id") or ep.get("id") or ep.get("epg") or idx),
            "title": title,
            "can_play": bool(
                not ep.get("coming_soon")
                and ep.get("playable") is not False
                and (ep.get("vod_url") or ep.get("url"))
            ),
        }
        if num > 0:
            entry["number"] = num
        dur = int(ep.get("duration") or 0)
        if dur >= 60:
            entry["duration"] = words.tr("{n} min").format(n=dur // 60)
        if ep.get("when"):
            entry["time"] = str(ep["when"])
        out.append(entry)
    return out


def _demo_programs(rows) -> list:
    cap = mediastick_ui_context.MAX_DEMO_ITEMS if mediastick_ui_context else _DEMO_ITEM_CAP
    out = []
    for r in list(rows or ())[:cap]:
        if not isinstance(r, dict):
            continue
        entry = {
            "id": str(r.get("epg") or r.get("id") or ""),
            "title": str(r.get("title") or ""),
            "live": bool(r.get("live")),
            "can_play": bool(r.get("live") or r.get("can_archive")),
        }
        if r.get("when"):
            entry["time"] = str(r["when"])
        out.append(entry)
    return out


def _build_modal_context(
    modal_kind, modal_card, modal_channel, modal_seasons, modal_tabs, modal_tab_idx,
    modal_rows, modal_movie_id, fav_keys, play_label, alt_label, demo,
) -> dict:
    fav_key = modal_card.fav_key if modal_card else (f"ch:{modal_channel.cid}" if modal_channel else "")
    is_fav = bool((modal_card and modal_card.fav) or (fav_key and fav_key in fav_keys))
    title = (modal_card.title if modal_card else "") or (modal_channel.name if modal_channel else "")
    modal = {
        "kind": modal_kind,
        "title": title,
        "fav": is_fav,
        "can_play": False,
        "can_archive": False,
        "demo": bool(demo),
    }
    if fav_key:
        modal["fav_key"] = fav_key
    if play_label:
        modal["play_label"] = play_label
    if alt_label:
        modal["alt_label"] = alt_label

    if modal_kind == "show":
        if modal_card:
            raw_key = str(modal_card.key or "")
            show_id = f"vod:{raw_key}" if (modal_card.kind == "series" and raw_key and not raw_key.startswith("vod:")) else raw_key
        else:
            show_id = f"vod:{modal_movie_id}" if modal_movie_id else ""
        if show_id:
            modal["show_id"] = show_id
        modal["can_play"] = bool(modal_seasons or (modal_card and modal_card.playable))
        seasons_list = []
        for i, s in enumerate(modal_seasons or ()):
            try:
                num = int(s.get("number") or (i + 1))
            except (TypeError, ValueError):
                num = i + 1
            seasons_list.append(num)
        if seasons_list:
            modal["seasons"] = seasons_list
            if 0 <= modal_tab_idx < len(seasons_list):
                modal["selected_season"] = seasons_list[modal_tab_idx]
        if demo and modal_rows:
            modal["episodes"] = _demo_episodes(modal_rows)
    elif modal_kind == "guide":
        cid = modal_channel.cid if modal_channel else (modal_card.cid if modal_card else "")
        if cid:
            modal["cid"] = cid
        modal["can_play"] = True
        modal["can_archive"] = bool(modal_channel and modal_channel.catchup and modal_card and modal_card.alt_url)
        days_list = [date.fromtimestamp(int(ts)).isoformat() for ts, _ in (modal_tabs or ())]
        if days_list:
            modal["days"] = days_list
            if 0 <= modal_tab_idx < len(days_list):
                modal["selected_day"] = days_list[modal_tab_idx]
        if demo and modal_rows:
            modal["programs"] = _demo_programs(modal_rows)
    elif modal_kind == "detail":
        if modal_card and modal_card.key:
            modal["show_id"] = str(modal_card.key)
        modal["can_play"] = bool(modal_card and modal_card.playable and modal_card.play_url)
        modal["can_archive"] = bool(modal_card and modal_card.alt_url)
    return modal


def _build_ui_context(
    section, chips, active_chip, sort_modes, sort_idx, search_query,
    modal_kind, modal_card, modal_channel, modal_seasons, modal_tabs, modal_tab_idx,
    modal_rows, modal_movie_id, fav_keys, play_label, alt_label, demo,
) -> dict:
    """Build the Pure Core v1 UI context document for SWEET.TV."""
    sec_list = [{"id": k, "label": words.section_title(k)} for k, _ in sections.RAIL]
    chips_list = (
        [{"id": k, "label": str(label), "active": k == active_chip} for k, label in chips if k not in ACTION_CHIPS]
        if section in sections.FILTERED_SECTIONS
        else []
    )
    sort_doc = None
    if section in ("movies", "series"):
        modes = sections.valid_sort_modes(sort_modes)
        cur = modes[sort_idx % len(modes)]
        sort_doc = {
            "id": str(cur["id"]),
            "label": words.tr(cur["name"]),
            "options": [{"id": str(m["id"]), "label": words.tr(m["name"])} for m in modes],
        }
    if modal_kind in ("show", "guide", "detail"):
        view = modal_kind
        modal_doc = _build_modal_context(
            modal_kind, modal_card, modal_channel, modal_seasons, modal_tabs, modal_tab_idx,
            modal_rows, modal_movie_id, fav_keys, play_label, alt_label, demo,
        )
    else:
        view = "section"
        modal_doc = None
    return {
        "v": 1,
        "app": "sweettv",
        "view": view,
        "section": section,
        "sections": sec_list,
        "chips": chips_list,
        "sort": sort_doc,
        "can_search": True,
        "search_query": search_query,
        "search_hint": _search_hint(section),
        "modal": modal_doc,
    }


def _decode_ui_cmd(raw_data):
    """Parse and validate a Phone -> TV `ui_cmd` payload for SWEET.TV; None when ignored or invalid."""
    if mediastick_ui_context is None:
        return None
    try:
        if isinstance(raw_data, str):
            if not raw_data.strip():
                return None
            payload = json.loads(raw_data)
            if isinstance(payload, str) and payload.strip():
                payload = json.loads(payload)
        elif isinstance(raw_data, dict):
            payload = raw_data
        else:
            return None
        cmd = mediastick_ui_context.validate_cmd(payload)
    except (ValueError, TypeError):
        return None
    return cmd if cmd.get("app") == "sweettv" else None


def _notify_ui_context():
    """Emit optional wakeup JSONRPC.NotifyAll on a daemon thread only when xbmc.Monitor exists."""
    if getattr(xbmc, "Monitor", None) is None:
        return
    req = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "JSONRPC.NotifyAll",
        "params": {
            "sender": "script.media-stick.home",
            "message": "mediastick.ui_context",
            "data": {},
        },
    })

    def _send():
        try:
            xbmc.executeJSONRPC(req)
        except Exception:
            pass

    threading.Thread(target=_send, daemon=True).start()


def _write_ui_context(doc: dict) -> None:
    """Write `doc` to ui-context.json guarding missing module/directory/OSError, waking panel when changed."""
    if panel_ui_context is None or mediastick_ui_context is None:
        return
    try:
        changed = panel_ui_context.write_context(doc)
    except (OSError, ValueError, TypeError) as e:
        ui.log(f"ui-context write failed: {e!r}", xbmc.LOGWARNING)
        return
    if changed:
        _notify_ui_context()


def _clear_ui_context() -> None:
    if mediastick_ui_context is None:
        return
    _write_ui_context(mediastick_ui_context.empty_context())


class _UiCmdMonitor(_MonitorBase):
    """Persistent Monitor listener for Phone -> TV `Other.mediastick.ui_cmd` notifications."""

    def __init__(self, window):
        super().__init__()
        self._window = window

    def onNotification(self, sender, method, data):
        window = self._window
        if window is not None and method == _UI_CMD_METHOD:
            window._on_ui_cmd(data)


def _make_cmd_monitor(window):
    base = getattr(xbmc, "Monitor", None)
    if base is not None and base is not _MonitorBase:
        class _BoundUiCmdMonitor(base):
            def __init__(self, target):
                super().__init__()
                self._window = target

            def onNotification(self, sender, method, data):
                target = self._window
                if target is not None and method == _UI_CMD_METHOD:
                    target._on_ui_cmd(data)

        return _BoundUiCmdMonitor(window)
    return _UiCmdMonitor(window)


def clock():
    return time.time()


def playing():
    try:
        return xbmc.Player().isPlaying()
    except Exception:
        return False


class SweetTV(Guide, DigitJump, Shelf, Find, xbmcgui.WindowXML):
    """Set up with setup() after construction: the Kodi window constructors take no extra arguments."""
    GRID_ID = ROW

    def _grid_id(self) -> int:
        return WIDE_ROW if self.section in WIDE_SECTIONS else ROW

    def _active_grid_pos(self) -> int:
        cid = self._focus()
        target = cid if cid in (ROW, WIDE_ROW) else self._grid_id()
        try:
            return max(0, self.getControl(target).getSelectedPosition())
        except RuntimeError:
            return 0
    MENU_ID = MENU
    DEMO_LOGOS = DEMO_LOGOS
    instance = None

    def setup(self, demo=False):
        words.set_language(files.language())
        self.demo = demo
        self._lock = threading.RLock()
        self._loading = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._timers = {}
        self._io = None
        self._window_props = {}
        self._shown_props = {}
        self.writer = None if demo else StateWriter(files.state_path())
        self.started = False
        self.looks = 0
        self.mode = self.kind = ""
        self.signed = False
        self.dropped = False
        self.waiting_since = None
        self.catalog = None
        self.raw_catalog = None
        self.demo_catalog = None
        self.stamp = self.mtime = None
        self.state = saved.normalize_state({})
        self.resume_doc = mr.empty()
        self.favs_doc = {"v": 1, "items": {}}
        self.fav_keys = set()
        self.cat_key = ""
        self.cat_names = {}
        self.items = {}
        self.shown = []
        self.menu_list = []
        self.numbered = False
        self.archive_any = False
        self.digits = ""
        self.play_at = 0.0
        self.session = None
        self.preview_video = bool(mr.read_preview_video())
        self.previewing = ""
        self._last_hover_cid = ""
        self._qr_focus_index = 0
        self._qr_focus_key = ""
        self._qr_dirty = False
        self._pre_search_pos = None
        self._autoplay_candidate = None
        self._enriched_epg_ids = set()
        self._cmd_monitor = None
        self._shelf_setup()
        self._find_setup()
        self._guide_setup()

    def onInit(self):
        if self.instance is not None:
            self.instance.bind(xbmcgui.getCurrentWindowId())
        if self._cmd_monitor is None:
            self._cmd_monitor = _make_cmd_monitor(self)
        for key, value in words.labels().items():
            self._prop(key, value)
        self._prop("demo", "1" if self.demo else "")
        self.preview_video = bool(mr.read_preview_video())
        self._prop("preview_video", "1" if self.preview_video else "")
        if not self.started:
            self.started = True
            if not self.demo:
                self.state = saved.merge_local(saved.load_state(files.state_path()), files.local_positions())
                self.resume_doc = mr.load()
                self.favs_doc = mr.load_favs()
                self._migrate_legacy_favs()
                self.fav_keys = mr.fav_keys(self.favs_doc)
                snap = quick_resume.load_snapshot("sweettv", "default")
                if snap and snap.get("section") in sections.SECTION_KEYS:
                    self.section = snap["section"]
                    raw_filter = str(snap.get("filter") or "")
                    if raw_filter:
                        if int(snap.get("schema_v") or 1) < 2 and raw_filter == "all":
                            raw_filter = "main"
                        self.filter_key = raw_filter
                    self._qr_focus_index = max(0, int(snap.get("focused_index") or 0))
                    self._qr_focus_key = str(snap.get("focused_key") or "")
                self.writer.start()
            if not self._try_instant_start(clock()):
                self._show_mode(data.EMPTY, self._status_props(words.status("", False, False, 0)))
        else:
            self._after_player()
            self._publish_ui_context()
        self._start_watch()
        threading.Thread(target=self._look, daemon=True).start()

    def stop(self):
        if self._qr_dirty:
            self._save_quick_resume(immediate=True)
        self._stop.set()
        if self._cmd_monitor is not None:
            self._cmd_monitor._window = None
            self._cmd_monitor = None
        self._preview_stop(send_stop=True, sync=True)
        self._cancel_warm()
        for timer in list(self._timers.values()):
            timer.cancel()
        if self._thread is not None:
            self._thread.join(2)
        if self.writer is not None:
            self.writer.stop()

    def _migrate_legacy_favs(self):
        legacy = self.state.get("favourites") or ()
        if not legacy:
            return
        existing = mr.fav_keys(self.favs_doc)
        now = int(self._now())
        changed = False
        for cid in legacy:
            key = f"ch:{cid}"
            if key not in existing:
                mr.toggle_fav(key, {"title": f"Channel {cid}"}, now=now)
                changed = True
        if changed:
            self.favs_doc = mr.load_favs()

    def _now(self):
        return clock()

    def _playing(self):
        return playing()

    # -- looking at the data (worker thread) --

    def _start_watch(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._watch, daemon=True)
            self._thread.start()

    def _watch(self):
        while not self._stop.wait(data.poll_interval(self.mode == data.DATA)):
            if not playing():
                self._look()

    def _look(self):
        if not self._loading.acquire(False):
            return
        try:
            if not self._stop.is_set():
                now = clock()
                self._apply(self._snapshot(now), now)
        except Exception as e:
            ui.log(f"SWEET.TV refresh failed: {e!r}", xbmc.LOGERROR)
        finally:
            self.looks += 1
            self._loading.release()

    def _demo_raw(self, now):
        return sweettv_demo.demo_data(now, DEMO_LOGOS)

    def _continue_cards(self, catalog=_UNSET, now=None) -> list:
        cat = self.catalog if catalog is _UNSET else catalog
        ts = self._now() if now is None else now
        if self.demo:
            return sections.continue_cards(self.resume_doc, cat, ts, self.fav_keys)
        return sections.continue_cards(
            self.resume_doc,
            cat,
            ts,
            self.fav_keys,
            recall_prog=lambda cid, epg, t=ts: files.recall_programme(cid, epg, now=t),
            recall_title=files.recall_title_detail,
        )

    def _try_instant_start(self, now) -> bool:
        if self.demo or not files.signed_in():
            return False
        has_cont = bool(self._continue_cards(None, now))
        ns = pages.namespace()
        ckey = pages.catalog_key("shows") if ns else None
        shows_hit = bool(ns and ckey and page_cache.get(ns, ckey, ttl=pages.PAGE_TTL, max_age=pages.PAGE_MAX_AGE))
        if not has_cont and not shows_hit:
            return False
        with self._lock:
            self.signed = True
            self._prop("signed", "1")
            self._prop("chip", words.chip(False, True))
            if self.section == "favourites" and self.fav_keys:
                pass
            elif self.section not in ("continue", "shows"):
                self.section = "continue" if has_cont else "shows"
            self._prop("wide_grid", "1" if self.section in WIDE_SECTIONS else "")
            self._prop("section_title", words.section_title(self.section))
            self._sync_page_search_label()
            self._fill_menu()
            if self.section == "continue":
                self._show_continue()
            elif self.section == "favourites":
                self._show_favourites()
            else:
                self._open_section("shows")
            self._show_mode(data.DATA, {})
        self._start_warm()
        return True

    def _snapshot(self, now) -> files.Snapshot:
        if self.demo:
            if self.demo_catalog is None:
                raw = self._demo_raw(now)
                self.raw_catalog = raw
                self.state = saved.normalize_state(sweettv_demo.demo_state(raw, now))
                self.resume_doc = sweettv_demo.demo_resume_doc(raw, now)
                self.favs_doc = sweettv_demo.demo_favs_doc(raw, now)
                self.fav_keys = set(self.favs_doc["items"].keys())
                self.demo_catalog = data.parse_catalog(raw, now)
            return files.Snapshot(True, self.demo_catalog, ("demo",), now, True, False)
        snap = files.snapshot(now, self.catalog, self.stamp, self.mtime)
        if snap.catalog is not None and snap.catalog is not self.catalog:
            raw = files.read_raw(now)
            if isinstance(raw, dict):
                self.raw_catalog = raw
        return snap

    def _apply(self, snap, now):
        mode = data.view_mode(snap.signed, snap.catalog)
        phone = None
        ip, kind = files.network()
        if mode == data.SIGNIN:
            phone = files.phone_page()
        with self._lock:
            if self._stop.is_set():
                return
            self.signed = bool(snap.signed)
            self._prop("signed", "1" if snap.signed else "")
            self._prop("chip", words.chip(self.demo, snap.signed))
            self._prop("ip", ip)
            self._prop("net", kind)
            if mode == data.DATA:
                self.waiting_since = None
                self._prop("notice", words.tr(STALE_NOTICE) if data.is_stale(snap.mtime, now) and not self.demo else "")
                if snap.catalog is not self.catalog:
                    self._install(snap.catalog, now)
                elif self.section == "channels":
                    self._refresh_channels(now)
                self.stamp, self.mtime = snap.stamp, snap.mtime
                self._show_mode(mode, {})
            elif mode == data.EMPTY and snap.signed and snap.catalog is None and self.mode == data.DATA:
                self.waiting_since = None
                self._prop("notice", "")
                self._show_mode(data.DATA, {})
            else:
                self._prop("notice", "")
                self._show_mode(mode, self._card_props(mode, snap, now, phone))
        if snap.signed:
            self.dropped = False
        elif not self.dropped:
            self.dropped = True
            if not self.demo:
                files.clear_store()
                ns = pages.namespace()
                if ns:
                    page_cache.drop_namespace(ns)
                    quick_resume.drop_snapshots("sweettv")

    def _card_props(self, mode, snap, now, phone):
        if mode == data.SIGNIN:
            self.waiting_since = None
            url, qr = phone
            return {**words.phone_steps(url), "phone_qr": qr}
        if self.waiting_since is None:
            self.waiting_since = now
        error = snap.catalog.error if snap.catalog else ""
        return self._status_props(words.status(error, snap.has_file, snap.unreadable, now - self.waiting_since))

    @staticmethod
    def _status_props(status):
        return {"msg_kind": status.kind, "msg_glyph": status.glyph, "msg_tint": status.tint,
                "msg_title": status.title, "msg_text": status.text, "msg_note": status.note}

    def _install(self, catalog, now):
        keep = self._focused_card()
        focus_cid = keep.cid if keep and keep.cid else self.state["last"]
        self.catalog = catalog
        self.cat_names = dict(catalog.categories)
        self.numbered = any(c.number for c in catalog.channels)
        self.archive_any = any(c.catchup for c in catalog.channels)
        if not self.section:
            has_cont = bool(self._continue_cards(catalog, now))
            self.section = "continue" if has_cont else "channels"
        self._prop("wide_grid", "1" if self.section in WIDE_SECTIONS else "")
        self._prop("section_title", words.section_title(self.section))
        self._sync_page_search_label()
        self._fill_menu()
        if self.section == "channels":
            self._show_channels(focus_cid)
        elif self.section == "continue":
            self._show_continue()
        elif self.section == "favourites":
            self._show_favourites()
        elif self.section in ("movies", "series", "shows", "search"):
            self._open_section(self.section, focus_cid=focus_cid)
        if not self.demo and self.signed:
            self._start_warm()

    def _refresh_channels(self, now):
        cards = [sections.channel_card(c, self.cat_names, now, self.resume_doc, self.fav_keys) for c in self.shown]
        for cid in (ROW, WIDE_ROW):
            is_wide = cid == WIDE_ROW
            try:
                ctrl = self.getControl(cid)
            except Exception:
                continue
            size = ctrl.size() if hasattr(ctrl, "size") else len(ctrl.items)
            for idx, card in enumerate(cards):
                if idx < size:
                    item = ctrl.getListItem(idx) if hasattr(ctrl, "getListItem") else ctrl.items[idx]
                    self._shown_props[(cid, idx)] = items.apply_card(
                        item, card, self._shown_props.get((cid, idx)), wide=is_wide
                    )
        self.cards = cards
        self._sync_hero()
        self._schedule_epg_hydration("channels", now=now)

    # -- the controls --

    def _prop(self, key, value):
        if self._window_props.get(key) != value:
            self._window_props[key] = value
            self.setProperty(key, value)

    def _show_mode(self, mode, props):
        for key, value in props.items():
            self._prop(key, value)
        kind = props.get("msg_kind", "")
        changed = (mode, kind) != (self.mode, self.kind)
        self.mode, self.kind = mode, kind
        self._prop("mode", mode)
        self._prop("msg_kind", kind)
        if mode != data.DATA:
            self._preview_stop()
            if changed:
                _clear_ui_context()
        elif changed:
            self._publish_ui_context()
        if changed or (mode == data.DATA and self._focus() == 0):
            self._focus_mode()

    def _focus_mode(self):
        if self.mode == data.SIGNIN:
            self._focus_on(SIGNIN_BUTTON)
        elif self.mode == data.DATA:
            self._focus_on(self._grid_id() if self.cards else MENU)
        elif self.kind != "loading":
            self._focus_on(RETRY)

    def _focus(self):
        try:
            return self.getFocusId()
        except RuntimeError:
            return 0

    def _focus_on(self, control_id, tries=12):
        for _ in range(tries):
            try:
                self.setFocusId(control_id)
                if self.getFocusId() == control_id:
                    return True
            except RuntimeError:
                pass
            xbmc.sleep(50)
        return False

    def _section_counts(self):
        cont = len(self._continue_cards())
        favs = len(self.fav_keys)
        chans = len(self.catalog.channels) if self.catalog else 0
        return {"continue": cont or None, "favourites": favs or None, "channels": chans or None}

    def _fill_menu(self):
        ctrl = self.getControl(MENU)
        self.menu_list = items.rail_items(self.section, self._section_counts())
        ctrl.reset()
        ctrl.addItems(self.menu_list)
        idx = next((i for i, k in enumerate(sections.SECTION_KEYS) if k == self.section), 0)
        ctrl.selectItem(idx)

    def _update_menu(self, follow=False):
        counts = self._section_counts()
        for idx, (li, (key, _)) in enumerate(zip(self.menu_list, sections.RAIL)):
            li.setProperty("active", "1" if key == self.section else "")
            c = counts.get(key)
            li.setLabel2(str(c) if c is not None else "")
            if follow and key == self.section:
                self.getControl(MENU).selectItem(idx)

    def _build_card_items(self, cards, start_idx=0, wide=False) -> list:
        cid = WIDE_ROW if wide else ROW
        out = []
        for idx, c in enumerate(cards):
            li = items.card_item(c, wide=wide)
            self._shown_props[(cid, start_idx + idx)] = dict(li.props) if hasattr(li, "props") else items.card_props(c, wide=wide)
            out.append(li)
        return out

    def _apply_cards(self, cards, focus_key="", empty_msg="", keep_pos=False):
        ctrl = self.getControl(ROW)
        old_pos = self._active_grid_pos() if keep_pos else 0
        self.cards = list(cards)
        self._shown_props = {}
        list_items = self._build_card_items(self.cards, wide=False)
        ctrl.reset()
        ctrl.addItems(list_items)
        try:
            wctrl = self.getControl(WIDE_ROW)
            wide_items = self._build_card_items(self.cards, wide=True)
            wctrl.reset()
            wctrl.addItems(wide_items)
        except Exception:
            pass
        if self.cards:
            pos = next((i for i, c in enumerate(self.cards) if c.key == focus_key), 0) if focus_key else min(
                max(0, old_pos), len(self.cards) - 1)
            ctrl.selectItem(pos)
            try:
                self.getControl(WIDE_ROW).selectItem(pos)
            except Exception:
                pass
        self._prop("emptycat", "" if self.cards else empty_msg)
        self._sync_hero()
        if not self._modal_open():
            self._publish_ui_context()

    def _append_cards(self, new_cards):
        if not new_cards:
            return
        ctrl = self.getControl(ROW)
        base = len(self.cards)
        self.cards.extend(new_cards)
        ctrl.addItems(self._build_card_items(new_cards, start_idx=base, wide=False))
        try:
            self.getControl(WIDE_ROW).addItems(self._build_card_items(new_cards, start_idx=base, wide=True))
        except Exception:
            pass
        self._prop("emptycat", "")
        if base == 0:
            self._sync_hero()

    def _select_grid(self, pos):
        if 0 <= pos < len(self.cards):
            self.getControl(ROW).selectItem(pos)
            try:
                self.getControl(WIDE_ROW).selectItem(pos)
            except Exception:
                pass
            self._sync_hero()

    def _focused_card(self):
        pos = self._active_grid_pos()
        return self.cards[pos] if 0 <= pos < len(self.cards) else None

    def _sync_hero(self, card=None, immediate=False):
        if card is None and self._modal_open():
            return
        card = card if card is not None else self._focused_card()
        banner = card.banner if card else ""
        if immediate or not banner or not self._window_props.get("hero_art"):
            self._cancel("hero_art")
            self._prop("hero_art", banner)
        else:
            self._later("hero_art", 0.18, lambda b=banner: self._prop("hero_art", b))
        info = sections.hero_info(card)
        if self._modal_open():
            info["has_guide"] = ""
            info["hero_guide"] = ""
        for k, v in info.items():
            self._prop(k, v)
        for cid, key in (
            (RESUME, "hero_play"), (BTN_ALT, "hero_alt"), (GUIDE_BUTTON, "hero_guide"), (BTN_FAV, "hero_fav"),
            (HERO_PLAY, "hero_play"), (HERO_ALT, "hero_alt"), (HERO_GUIDE, "hero_guide"), (HERO_FAV, "hero_fav"),
        ):
            try:
                self.getControl(cid).setLabel(info[key])
            except Exception:
                pass

    # -- section switching --

    def _restore_section_view(self):
        with self._lock:
            if self._modal_open():
                self._guide_close()
            sec = self.section
            if sec == "channels":
                self._show_channels()
            elif sec == "continue":
                self._show_continue()
            elif sec == "favourites":
                self._show_favourites()
            elif sec == "shows":
                filtered = sections.filter_shows(self.shows_raw, self.show_filter)
                cards = [sections.show_card(r, self.fav_keys) for r in filtered]
                self.shows_all = cards
                self._apply_cards(cards[:PAGE_SIZE], empty_msg=words.tr("No shows with episodes in the archive yet."))
            elif sec in ("series", "movies"):
                cards = [sections.vod_card(r, kind="series" if sec == "series" else "movie",
                                          resume_doc=self.resume_doc, favs=self.fav_keys) for r in self.cat_items]
                self._apply_cards(cards, empty_msg=words.tr("Nothing here yet."))
        self._publish_ui_context()

    def _open_section(self, key, focus_cid="", sync_menu=False):
        with self._lock:
            self._preview_stop()
            self._cancel_chip()
            self._pre_search_pos = None
            self.section = key
            self.page_query = ""
            self._prop("wide_grid", "1" if key in WIDE_SECTIONS else "")
            self._prop("section_title", words.section_title(key))
            self._sync_page_search_label()
            self._update_menu(follow=sync_menu)
            if key == "search":
                self._set_chips("search", sections.search_chips())
                self._prop("hint", words.section_hint("films"))
                if self.search_cards:
                    self._apply_cards(self.search_cards)
                else:
                    self._load_top_search()
            elif key == "continue":
                self._set_chips("continue", [])
                self._prop("hint", words.section_hint("films"))
                self._show_continue()
            elif key == "favourites":
                self._set_chips("favourites", [])
                self._prop("hint", words.section_hint("films"))
                self._show_favourites()
            elif key == "shows":
                self._set_chips("shows", sections.show_chips())
                self._prop("hint", words.section_hint("shows"))
                self._load_shows()
            elif key in ("series", "movies"):
                self.genre_id = 0
                self._set_chips(key, sections.catalog_chips(self.genres, self.sort_modes, self.sort_idx))
                self._prop("hint", words.section_hint("shows" if key == "series" else "films"))
                self._load_catalog(key, offset=0)
            elif key == "channels":
                self._show_channels(focus_cid)
        if self.cards and self.mode == data.DATA and self._focus() in (ROW, WIDE_ROW) and self._focus() != self._grid_id():
            self._focus_on(self._grid_id())
        self._qr_dirty = True
        self._save_quick_resume()
        self._publish_ui_context()

    def _save_quick_resume(self, immediate=False):
        if self.demo or not self.started or not self.signed or not self.section:
            return
        pos = self._active_grid_pos()
        card = self.cards[pos] if 0 <= pos < len(self.cards) else None
        fkey = card.key if card is not None else ""
        snap = quick_resume.build_sweettv_snapshot(
            section=self.section,
            filter=self.filter_key,
            focused_index=pos,
            focused_key=fkey,
            cards=self.cards[:24],
        )
        quick_resume.save_snapshot(
            "sweettv",
            "default",
            snap,
            debounce_s=0.0 if immediate else quick_resume.DEBOUNCE_S,
        )

    def _fill_row(self, key, focus_cid="", sync_menu=False):
        if key == data.ALL:
            self.filter_key = "all"
            self._open_section("channels", focus_cid=focus_cid, sync_menu=sync_menu)
        elif key == data.RECENT:
            self._open_section("continue", sync_menu=sync_menu)
        elif key == data.FAVOURITES:
            self._open_section("favourites", sync_menu=sync_menu)
        elif key in sections.SECTION_KEYS:
            self._open_section(key, focus_cid=focus_cid, sync_menu=sync_menu)

    def _show_continue(self, keep_pos=False):
        if not self.demo:
            self.resume_doc = mr.load()
        cards = self._continue_cards()
        self._apply_cards(cards, empty_msg=words.tr("Nothing in Continue yet."), keep_pos=keep_pos)
        self._schedule_epg_hydration("continue", cards=cards)

    def _show_favourites(self, keep_pos=False):
        if not self.demo:
            self.favs_doc = mr.load_favs()
            self.fav_keys = mr.fav_keys(self.favs_doc)
        recall = None if self.demo else files.recall_title_detail
        cards = sections.favourites_cards(
            self.favs_doc, self.catalog, self.cat_names, self._now(), self.resume_doc, recall_title=recall
        )
        self._apply_cards(cards, empty_msg=words.tr("No favourites yet."), keep_pos=keep_pos)
        self._schedule_epg_hydration("favourites", cards=cards)

    def _show_channels(self, focus_cid=""):
        if not self.catalog:
            return
        chips = sections.channel_chips(self.catalog.channels, self.catalog.categories)
        valid_keys = {k for k, _ in chips}
        if self.filter_key not in valid_keys:
            self.filter_key = "main" if "main" in valid_keys else (chips[0][0] if chips else "all")
        self.shown = sections.filter_channels(self.catalog.channels, self.filter_key, cat_names=self.catalog.categories)
        self._set_chips("channels", chips)
        self._prop("hint", words.hint_line(self.numbered, self.archive_any))
        now = self._now()
        cards = [sections.channel_card(c, self.cat_names, now, self.resume_doc, self.fav_keys) for c in self.shown]
        self._apply_cards(cards, focus_key=focus_cid, empty_msg=words.tr("No channels here."))
        self._schedule_epg_hydration("channels", now=now)

    def _collect_unenriched_epg_ids(self, section: str, cards=None, now=None) -> list:
        if self.demo:
            return []
        ts = self._now() if now is None else now
        ch_by_id = {c.cid: c for c in self.catalog.channels} if self.catalog else {}
        ids, seen = [], set()

        def _add(eid):
            if eid and eid not in self._enriched_epg_ids and eid not in seen:
                seen.add(eid)
                ids.append(eid)

        if section == "channels":
            for ch in self.shown:
                cur, _ = data.now_next(ch, ts)
                if cur and cur.epg_id and not cur.image:
                    _add(cur.epg_id)
                if len(ids) >= 40:
                    break
        elif section == "favourites":
            for card in (cards if cards is not None else self.cards):
                if card.kind == "channel" and card.cid:
                    ch = ch_by_id.get(card.cid)
                    if ch is not None:
                        cur, _ = data.now_next(ch, ts)
                        if cur and cur.epg_id and not cur.image:
                            _add(cur.epg_id)
                    if len(ids) >= 40:
                        break
        elif section == "continue":
            for card in (cards if cards is not None else self.cards):
                if card.kind == "programme" and card.epg:
                    ch = ch_by_id.get(card.cid)
                    if not card.wide_art or (ch is not None and (card.title == ch.name or card.wide_art == ch.banner)):
                        _add(card.epg)
                    if len(ids) >= 40:
                        break
        return ids[:40]

    def _schedule_epg_hydration(self, section: str, cards=None, now=None):
        if self.demo:
            return
        with self._lock:
            epg_ids = self._collect_unenriched_epg_ids(section, cards=cards, now=now)
            if not epg_ids:
                return
            self._enriched_epg_ids.update(epg_ids)
        self._in_worker(self._hydrate_epg_art, epg_ids)

    def _hydrate_epg_art(self, epg_ids):
        if self.demo or self._stop.is_set() or not epg_ids:
            return
        now = self._now()
        updated = files.enrich_epg_art(epg_ids, now=now)
        if not updated or self._stop.is_set():
            return
        snap = files.snapshot(now, self.catalog, None, self.mtime)
        with self._lock:
            if self._stop.is_set():
                return
            if snap.catalog is not None and not snap.catalog.error:
                self.catalog = snap.catalog
                self.cat_names = dict(snap.catalog.categories)
                self.stamp, self.mtime = snap.stamp, snap.mtime
                if self.shown:
                    by_id = {c.cid: c for c in self.catalog.channels}
                    self.shown = [by_id[c.cid] for c in self.shown if c.cid in by_id]
            if self.section == "channels":
                self._refresh_channels(now)
            elif self.section == "continue" and not self.page_query:
                self._show_continue(keep_pos=True)
            elif self.section == "favourites" and not self.page_query:
                self._show_favourites(keep_pos=True)

    # -- keys & clicks --

    def onAction(self, action):
        action_id = action.getId()
        if action_id in ui.BACK_ACTIONS:
            if self._cancel_autoplay():
                return
            self._preview_stop()
            if self._modal_open():
                self._guide_close()
            elif self.digits:
                self._digits_clear()
            elif self.mode == data.DATA and self._focus() in (PAGE_SEARCH, HERO_PLAY, HERO_ALT, HERO_GUIDE, HERO_FAV):
                if self._focus() == PAGE_SEARCH and self._pre_search_pos is not None and self.cards:
                    pos = max(0, min(self._pre_search_pos, len(self.cards) - 1))
                    self._pre_search_pos = None
                    self._select_grid(pos)
                self._focus_on(self._grid_id() if self.cards else MENU)
            elif self.mode == data.DATA and self._focus() in (ROW, WIDE_ROW) and self.page_query:
                self.page_query = ""
                self._sync_page_search_label()
                self._restore_section_view()
            elif self.mode == data.DATA and self._focus() in (ROW, WIDE_ROW, RESUME, BTN_ALT, GUIDE_BUTTON, BTN_FAV,
                                                              HERO_PLAY, HERO_ALT, HERO_GUIDE, HERO_FAV, CHIPS):
                if self._focus() == CHIPS:
                    self._cancel_chip()
                self._focus_on(MENU)
            else:
                self.close()
            return
        prev_focus = self._focus()
        if self.mode == data.DATA:
            digit = data.digit_of(action_id, action.getButtonCode())
            if action_id == ACTION_CONTEXT_MENU:
                self._preview_stop()
                if self._modal_open() or self._window_props.get("modal"):
                    self._guide_close()
                    self._prop("modal", "")
                    self._focus_on(MENU)
                elif prev_focus == MENU:
                    self._cancel("menu")
                    self._apply_menu()
                    self._focus_on(self._grid_id() if self.cards else PAGE_SEARCH)
                else:
                    if prev_focus == CHIPS:
                        self._cancel_chip()
                    self._focus_on(MENU)
                return
            if self._modal_open():
                if self.modal_kind == "guide" and prev_focus == GUIDE and action_id in (ACTION_MOVE_LEFT, ACTION_MOVE_RIGHT) and self.modal_tabs:
                    step = -1 if action_id == ACTION_MOVE_LEFT else 1
                    target = max(0, min(len(self.modal_tabs) - 1, self.modal_tab_idx + step))
                    if target != self.modal_tab_idx:
                        self._modal_select_tab(target, keep_focus=True)
                    return
                if digit is not None:
                    return
            else:
                if digit is not None:
                    if self.numbered and self.section == "channels":
                        self._preview_stop()
                        self._digit(digit)
                    return
                if prev_focus == CHIPS and action_id in (ACTION_MOVE_UP, ACTION_MOVE_DOWN):
                    self._flush_chip()
                    if action_id == ACTION_MOVE_DOWN and not self.cards:
                        return
                elif action_id == ACTION_MOVE_RIGHT and prev_focus == MENU:
                    self._cancel("menu")
                    self._apply_menu()
                elif action_id == ACTION_MOVE_RIGHT and prev_focus == ROW:
                    pos = self._active_grid_pos()
                    if self.cards and (pos % 5 == 4 or pos == len(self.cards) - 1):
                        self._pre_search_pos = pos
                        self._focus_on(PAGE_SEARCH)
                        return
        super().onAction(action)
        cur_focus = self._focus()
        if self.mode == data.DATA and not self._modal_open():
            if prev_focus == CHIPS and cur_focus != CHIPS:
                self._cancel_chip()
            if cur_focus == CHIPS and action_id in (ACTION_MOVE_LEFT, ACTION_MOVE_RIGHT):
                key = self._selected_chip_key()
                if not key or key in ACTION_CHIPS or key == self._active_chip_key():
                    self._cancel_chip()
                else:
                    delay = CHIP_REMOTE_DELAY if self.section in ("movies", "series") else CHIP_LOCAL_DELAY
                    expected_sec = self.section
                    self._pending_chip_key = key
                    self._later("chip", delay, lambda s=expected_sec, k=key: self._on_chip_timer(s, k))
        if not self._modal_open() and cur_focus in (ROW, WIDE_ROW):
            self._sync_hero()
            if action_id in (ACTION_MOVE_RIGHT, ACTION_MOVE_DOWN):
                self._maybe_paginate()
        elif action_id in (ACTION_MOVE_UP, ACTION_MOVE_DOWN) and cur_focus == MENU:
            self._later("menu", MENU_DELAY, self._apply_menu)
        self._sync_preview_dwell()

    def onClick(self, control_id):
        try:
            if control_id in (ROW, WIDE_ROW):
                self._ok_card()
            elif control_id == MENU:
                self._cancel("menu")
                pos = self.getControl(MENU).getSelectedPosition()
                if 0 <= pos < len(sections.SECTION_KEYS):
                    key = sections.SECTION_KEYS[pos]
                    if key == "search" and self.section == "search":
                        self._ask_search()
                        return
                    if key != self.section:
                        self._open_section(key)
                    if self.cards:
                        self._focus_on(self._grid_id())
            elif control_id == RESUME:
                mk = getattr(self, "modal_kind", "")
                if mk == "show":
                    self._play_next_up()
                elif mk == "guide":
                    self._play_card(self.modal_card)
                elif mk == "detail":
                    self._play_card(self.modal_card, close_detail=True)
                else:
                    self._ok_card()
            elif control_id == HERO_PLAY:
                self._play_focused_card()
            elif control_id in (BTN_ALT, HERO_ALT):
                self._alt_action()
            elif control_id in (GUIDE_BUTTON, HERO_GUIDE):
                self._guide_show()
            elif control_id in (BTN_FAV, HERO_FAV):
                self._toggle_favourite()
            elif control_id == CHIPS:
                self._chip_click()
            elif control_id == MODAL_TABS:
                self._modal_select_tab(self.getControl(MODAL_TABS).getSelectedPosition())
            elif control_id in (GUIDE, SHOW_EPISODES):
                self._modal_click()
            elif control_id == SIGNIN_BUTTON:
                self._signin()
            elif control_id == PAGE_SEARCH:
                self._ask_page_search()
            elif control_id == RETRY:
                self._look_soon()
        except Exception as e:
            ui.log(f"click {control_id} failed: {e!r}", xbmc.LOGERROR)

    def _apply_menu(self):
        with self._lock:
            pos = self.getControl(MENU).getSelectedPosition()
            if 0 <= pos < len(sections.SECTION_KEYS):
                key = sections.SECTION_KEYS[pos]
                if key != self.section:
                    self._open_section(key)

    def _ok_card(self):
        was_detail = getattr(self, "modal_kind", "") == "detail"
        card = getattr(self, "modal_card", None) if was_detail else self._focused_card()
        if card is None or card.kind == "skeleton":
            return
        if card.kind in ("show_vod", "show_epg", "show_tv", "series"):
            self._open_show_modal(card)
            return
        if not was_detail and card.kind == "channel" and card.cid:
            self._open_channel_hub(card.cid)
            return
        if not was_detail and card.kind == "programme" and self.section == "search" and card.cid:
            self._open_channel_hub(card.cid, target_day=card.start, target_epg=card.epg)
            return
        if card.kind == "movie" and not was_detail and self.section not in WIDE_SECTIONS:
            self._open_detail_modal(card)
            return
        self._play_card(card, close_detail=was_detail)

    def _play_focused_card(self):
        card = self._focused_card()
        if card is None or card.kind == "skeleton":
            return
        if card.kind in ("show_vod", "show_epg", "show_tv", "series"):
            self._open_show_modal(card)
            return
        self._play_card(card)

    def _play_card(self, card, from_start=False, close_detail=False):
        if card is None or card.kind == "skeleton":
            return
        url = card.alt_url if from_start else card.play_url
        if not card.playable or not url:
            if card.kind == "movie" and words.tr("Soon") not in (card.meta or ""):
                ui.notify(words.tr("Not included in your SWEET.TV subscription."))
            else:
                ui.notify(words.tr("This programme has not aired yet."))
            return
        if close_detail:
            self._guide_close()
        if card.kind == "channel":
            if from_start and card.epg:
                session = play.Session(card.cid, card.epg, card.title, card.start, card.stop, url=url)
                notify_spec = {
                    "kind": "epg",
                    "cid": card.cid,
                    "epg_id": card.epg,
                    "start_offset": 0,
                    "from_start": True,
                    "title": card.title,
                }
                self._start_playback(url, cid=card.cid, session=session, notify_spec=notify_spec)
            else:
                notify_spec = {"kind": "live", "cid": card.cid, "title": card.title}
                self._start_playback(url, cid=card.cid, notify_spec=notify_spec)
        else:
            pos = 0 if from_start else card.resume_pos
            ep_mode = card.kind == "episode"
            session = play.Session(card.cid, card.epg, card.title, card.start, card.stop,
                                   url=url, episode_mode=ep_mode)
            notify_spec = {
                "url": url,
                "start_offset": pos,
                "from_start": bool(from_start),
                "title": card.title,
                "episode_mode": ep_mode,
            }
            self._start_playback(url, cid=card.cid, session=session, seek_to=pos, notify_spec=notify_spec)

    def _alt_action(self):
        card = getattr(self, "modal_card", None) if self._modal_open() else self._focused_card()
        if card is None:
            return
        if card.kind in ("show_vod", "show_epg", "show_tv", "series"):
            self._open_show_modal(card)
            return
        if card.alt_url:
            self._play_card(card, from_start=True, close_detail=(getattr(self, "modal_kind", "") == "detail"))

    # -- playback & resume --

    def _start_playback(self, url="", cid="", session=None, seek_to=0, notify_spec=None):
        if self.demo:
            ui.notify(words.tr("Demo: nothing is played."))
            return
        if not url and not notify_spec:
            return
        now = self._now()
        self._preview_stop(send_stop=False)
        spec = dict(notify_spec) if notify_spec else {
            "url": url,
            "start_offset": seek_to,
            "from_start": seek_to == 0,
        }
        payload_json = play.notify_request(**spec)
        with self._lock:
            if cid:
                self.state = saved.record_played(self.state, cid, now)
                self._update_menu()
            self.session = session
            self._autoplay_candidate = None
        if self.writer is not None and cid:
            self.writer.submit(self.state)
        self.play_at = now
        self._in_worker(self._start_stream, payload_json, session)

    def _start_stream(self, payload_json, session):
        xbmc.executeJSONRPC(payload_json)
        if session is not None:
            play.follow(session, self._player(), self._stop, self._report)

    def _player(self):
        if self._io is None:
            self._io = play.PlayerIO()
        return self._io

    @staticmethod
    def _ep_playable(ep) -> bool:
        return isinstance(ep, dict) and not ep.get("coming_soon") and ep.get("playable") is not False and bool(
            ep.get("vod_url") or ep.get("url")
        )

    def _next_episode_after(self, session):
        if self.modal_kind != "show" or not self.modal_seasons or session is None:
            return None
        s_url = session.url.split("?", 1)[0]
        for si, season in enumerate(self.modal_seasons):
            eps = season.get("episodes") or ()
            for ei, ep in enumerate(eps):
                ep_url = str(ep.get("vod_url") or ep.get("url") or "").split("?", 1)[0]
                match_url = bool(s_url and ep_url and ep_url == s_url)
                match_epg = bool(session.cid and session.epg
                                 and str(ep.get("cid") or "") == session.cid
                                 and str(ep.get("epg") or "") == session.epg)
                if match_url or match_epg:
                    if not self.modal_flat_tv:
                        s_num = int(season.get("number") or (si + 1))
                        for cand in eps[ei + 1:]:
                            if self._ep_playable(cand):
                                return dict(cand), s_num
                        for nsi in range(si + 1, len(self.modal_seasons)):
                            nxt_season = self.modal_seasons[nsi]
                            nxt_num = int(nxt_season.get("number") or (nsi + 1))
                            for cand in (nxt_season.get("episodes") or ()):
                                if self._ep_playable(cand):
                                    return dict(cand), nxt_num
                    else:
                        for idx in range(ei - 1, -1, -1):
                            cand = eps[idx]
                            if self._ep_playable(cand):
                                return dict(cand), 1
                    return None
        return None

    def _cancel_autoplay(self) -> bool:
        had = bool(self._timers.get("autoplay") or self._autoplay_candidate or self._window_props.get("autoplay_text"))
        self._cancel("autoplay")
        self._autoplay_candidate = None
        self._prop("autoplay_text", "")
        return had

    def _start_autoplay(self, row, season_num, remaining=AUTOPLAY_SECONDS):
        if self._stop.is_set() or self.modal_kind != "show":
            self._cancel_autoplay()
            return
        if remaining <= 0:
            self._prop("autoplay_text", "")
            self._play_modal_row(row, season_num=season_num)
            return
        self._prop("autoplay_text", words.tr("Next episode in {n}s").format(n=remaining))
        self._later("autoplay", 1.0, lambda: self._start_autoplay(row, season_num, remaining - 1))

    def _report(self, session, pos, total):
        with self._lock:
            if self.session is not session:
                return
            self.session = None
            now = self._now()
            natural_end = bool(total > 0 and (total - pos <= mr.END_MARGIN or pos >= 0.97 * total))
            if natural_end and getattr(session, "episode_mode", False) and self.modal_kind == "show":
                self._autoplay_candidate = self._next_episode_after(session)
            else:
                self._autoplay_candidate = None
            if session.url:
                meta = {"title": session.title, "start": session.start, "stop": session.stop}
                if getattr(session, "season", 0) > 0:
                    meta["season"] = session.season
                if getattr(session, "episode", 0) > 0:
                    meta["episode"] = session.episode
                if getattr(session, "thumb", ""):
                    meta["thumb"] = session.thumb
                self.resume_doc = mr.record(self.resume_doc, session.url, pos, total, now, meta)
                mr.save(self.resume_doc)
            if session.cid and session.epg:
                self.state = saved.record_position(self.state, session.cid, session.programme(), pos, total, now)
                if self.writer is not None:
                    self.writer.submit(self.state)

    def _after_player(self):
        if self.play_at and clock() - self.play_at > RETURN_GRACE:
            self.play_at = 0.0
            self._in_worker(self._stop_stream)
            self._in_worker(self._focus_back)

    def _stop_stream(self):
        io = self._player()
        session = self.session
        if session is not None:
            seen = io.position()
            if seen:
                self._report(session, *seen)
        if io.playing():
            io.stop()

    def _focus_back(self):
        if self.modal_kind == "show":
            self._refresh_show_modal_progress()
            with self._lock:
                cand = self._autoplay_candidate
                self._autoplay_candidate = None
            if cand is not None:
                self._start_autoplay(cand[0], cand[1])
        elif self.section == "continue" and not self._modal_open():
            self._show_continue()
        if self.mode == data.DATA and self._focus() not in (MENU, ROW, WIDE_ROW, PAGE_SEARCH, HERO_PLAY, HERO_ALT,
                                                             HERO_GUIDE, HERO_FAV, RESUME, BTN_ALT, GUIDE_BUTTON,
                                                             BTN_FAV, GUIDE, SHOW_EPISODES):
            target = (SHOW_EPISODES if self.modal_kind == "show" else GUIDE) if self._modal_open() else self._grid_id()
            self._focus_on(target)

    def _can_preview(self, card) -> bool:
        return (
            bool(self.preview_video)
            and not self.demo
            and not self._stop.is_set()
            and self.mode == data.DATA
            and self.section == "channels"
            and not self._modal_open()
            and self._focus() in _PREVIEW_FOCUS
            and card is not None
            and card.kind == "channel"
            and bool(card.playable)
            and bool(card.cid)
        )

    def _sync_preview_dwell(self):
        with self._lock:
            card = self._focused_card()
            if not self._can_preview(card):
                if self.previewing or self._window_props.get("preview_active") or self._timers.get("preview"):
                    self._preview_stop()
                else:
                    self._last_hover_cid = ""
                return
            cid = card.cid
            if cid == self._last_hover_cid:
                return
            self._preview_stop()
            self._last_hover_cid = cid
            self._later("preview", PREVIEW_DELAY, self._preview_start)

    def _preview_start(self):
        with self._lock:
            card = self._focused_card()
            if not self._can_preview(card):
                return
            cid = card.cid
            if self.previewing == cid:
                return
            self.previewing = cid
            self._prop("preview_active", "1")
            payload_json = play.notify_request(
                kind="live",
                cid=cid,
                title=card.title,
                preview=True,
            )
            xbmc.executeJSONRPC(payload_json)

    def _preview_stop(self, send_stop=True, sync=False):
        with self._lock:
            self._cancel("preview")
            self._last_hover_cid = ""
            was_previewing = bool(self.previewing or self._window_props.get("preview_active"))
            self.previewing = ""
            self._prop("preview_active", "")
            if send_stop and was_previewing and not self.demo:
                req = play.stop_preview_request()
                if sync:
                    xbmc.executeJSONRPC(req)
                else:
                    self._in_worker(xbmc.executeJSONRPC, req)

    def _toggle_favourite(self):
        in_modal = self._modal_open()
        card = getattr(self, "modal_card", None) if in_modal else self._focused_card()
        if card is None or not card.fav_key:
            return
        with self._lock:
            if self.demo:
                items_map = self.favs_doc["items"]
                if card.fav_key in items_map:
                    del items_map[card.fav_key]
                    added = False
                else:
                    items_map[card.fav_key] = {
                        "title": card.title,
                        "thumb": card.art,
                        "banner": card.banner,
                        "wide_art": card.wide_art,
                        "at": int(self._now()),
                    }
                    added = True
            else:
                added, _ = mr.toggle_fav(
                    card.fav_key,
                    {"title": card.title, "thumb": card.art, "banner": card.banner, "wide_art": card.wide_art},
                    now=self._now(),
                )
                self.favs_doc = mr.load_favs()
            self.fav_keys = set(self.favs_doc["items"].keys())
            updated = card._replace(fav=added)
            if in_modal:
                self.modal_card = updated
                self._sync_hero(updated, immediate=True)
                if self.modal_kind == "show":
                    self._sync_show_cta(self.modal_next_up)
                elif self.modal_kind == "guide" and self.modal_channel is not None:
                    self._sync_channel_hub_ctas(self.modal_channel, updated)
            pos = self._active_grid_pos()
            if self.section == "favourites" and not added and not in_modal:
                self._show_favourites()
                if self.cards:
                    self._select_grid(min(pos, len(self.cards) - 1))
            elif 0 <= pos < len(self.cards) and self.cards[pos].key == card.key:
                self.cards[pos] = updated
                for cid in (ROW, WIDE_ROW):
                    is_wide = cid == WIDE_ROW
                    try:
                        ctrl = self.getControl(cid)
                        li = ctrl.getListItem(pos) if hasattr(ctrl, "getListItem") else ctrl.items[pos]
                        self._shown_props[(cid, pos)] = items.apply_card(
                            li, updated, self._shown_props.get((cid, pos)), wide=is_wide
                        )
                    except Exception:
                        pass
                if not in_modal:
                    self._sync_hero()
            self._update_menu()
        self._publish_ui_context()

    # -- UI context & Phone Touch Bar commands --

    def _publish_ui_context(self):
        if self._stop.is_set() or panel_ui_context is None or mediastick_ui_context is None:
            return
        with self._lock:
            if self._stop.is_set():
                return
            sec = self.section
            active_chip = self._active_chip_key(sec)
            search_q = self.search_query if sec == "search" else getattr(self, "page_query", "")
            doc = _build_ui_context(
                section=sec,
                chips=list(self.chips),
                active_chip=active_chip,
                sort_modes=list(self.sort_modes),
                sort_idx=self.sort_idx,
                search_query=search_q,
                modal_kind=getattr(self, "modal_kind", ""),
                modal_card=getattr(self, "modal_card", None),
                modal_channel=getattr(self, "modal_channel", None),
                modal_seasons=list(getattr(self, "modal_seasons", ()) or ()),
                modal_tabs=list(getattr(self, "modal_tabs", ()) or ()),
                modal_tab_idx=int(getattr(self, "modal_tab_idx", 0) or 0),
                modal_rows=list(getattr(self, "modal_rows", ()) or ()),
                modal_movie_id=str(getattr(self, "modal_movie_id", "") or ""),
                fav_keys=set(self.fav_keys),
                play_label=self._window_props.get("hero_play", ""),
                alt_label=self._window_props.get("hero_alt", ""),
                demo=self.demo,
            )
        _write_ui_context(doc)

    def _on_ui_cmd(self, raw_data):
        if self._stop.is_set():
            return
        cmd = _decode_ui_cmd(raw_data)
        if cmd is None:
            return
        threading.Thread(target=self._dispatch_ui_cmd, args=(cmd,), daemon=True).start()

    def _dispatch_ui_cmd(self, cmd):
        with self._lock:
            if self._stop.is_set():
                return
            action = cmd.get("cmd")
            if action == "set_section":
                section = cmd.get("section", "")
                if section not in sections.SECTION_KEYS:
                    return
                self._preview_stop()
                if self._modal_open():
                    self._guide_close()
                self._open_section(section, sync_menu=True)
            elif action == "set_filter":
                self._preview_stop()
                if self._modal_open():
                    self._guide_close()
                self._apply_chip_key(cmd.get("id", ""), allow_action=False)
            elif action == "sort":
                self._preview_stop()
                self._sort_by_id(cmd.get("sort", ""))
            elif action == "search":
                self._preview_stop()
                if self._modal_open():
                    self._guide_close()
                query = cmd.get("query", "")
                if self.section == "search":
                    self._execute_search(query, allow_empty=True)
                else:
                    self._execute_page_search(query)
            elif action == "play":
                self._preview_stop()
                mk = getattr(self, "modal_kind", "")
                if mk == "show":
                    self._play_next_up()
                elif mk == "guide":
                    self._play_card(self.modal_card)
                elif mk == "detail":
                    self._play_card(self.modal_card, close_detail=True)
                else:
                    self._play_focused_card()
            elif action == "play_from_start":
                self._preview_stop()
                self._alt_action()
            elif action == "toggle_fav":
                self._toggle_favourite()
            elif action == "select_tab":
                if self._modal_open():
                    self._modal_select_tab(cmd["idx"])
            elif action == "play_episode":
                self._preview_stop(send_stop=False)
                self._play_episode_at(cmd["idx"], cmd.get("season"))
            elif action == "play_epg":
                self._preview_stop(send_stop=False)
                self._play_epg_at(cmd["idx"])

    # -- timers & workers --

    def _later(self, name, delay, function):
        self._cancel(name)
        timer = threading.Timer(delay, self._guarded, args=(function,))
        timer.daemon = True
        self._timers[name] = timer
        timer.start()

    def _cancel(self, name):
        timer = self._timers.pop(name, None)
        if timer is not None:
            timer.cancel()

    @staticmethod
    def _guarded(function, *args):
        try:
            function(*args)
        except Exception as e:
            ui.log(f"background job failed: {e!r}")

    def _in_worker(self, function, *args):
        thread = threading.Thread(target=self._guarded, args=(function,) + args, daemon=True)
        thread.start()
        return thread

    def _look_soon(self):
        threading.Thread(target=self._look, daemon=True).start()

    def _signin(self):
        from resources.lib import accounts
        accounts.signin_service("sweettv")
        self._look_soon()


def main(args):
    """Entry for `RunScript(script.media-stick.home,sweettv,open|demo)`. True when the window was shown."""
    instance = single_instance.claim(xbmcgui.Window(ui.HOME), RUNNING)
    if instance is None:
        return False
    window = None
    try:
        window = ui.load(SweetTV, XML)
        window.instance = instance
        window.setup(demo=bool(args) and args[0] == "demo")
        window.doModal()
    finally:
        if window is not None:
            try:
                window.stop()
            finally:
                window._cmd_monitor = None
        _clear_ui_context()
        instance.release()
    return True
