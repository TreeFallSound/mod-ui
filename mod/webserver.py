#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import sys
import time
import tarfile
import urllib.parse
import unicodedata
import zipfile

try:
    sys.modules['tornado'] = __import__('tornado')
except ModuleNotFoundError:
    pass

from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from random import randint
from tornado import gen, iostream, web, websocket
from tornado.escape import squeeze, url_escape, xhtml_escape
from tornado.ioloop import IOLoop
from tornado.template import Loader
from tornado.util import unicode_type
from uuid import uuid4

try:
    from signal import signal, SIGUSR1, SIGUSR2
    haveSignal = True
except ImportError:
    haveSignal = False

from mod import hostinfo
from mod.profile import Profile
from mod.settings import (DESKTOP, DESKTOP_UPDATE_CHECK, DESKTOP_PLATFORM, LOG, DEV_API,
                          HTML_DIR, DOWNLOAD_TMP_DIR, DEVICE_KEY, DEVICE_WEBSERVER_PORT,
                          CLOUD_HTTP_ADDRESS, PLUGINS_HTTP_ADDRESS, PEDALBOARDS_HTTP_ADDRESS, CONTROLCHAIN_HTTP_ADDRESS,
                          USER_BANKS_JSON_FILE,
                          LV2_PLUGIN_DIR, LV2_PEDALBOARDS_DIR, LV2_FACTORY_PEDALBOARDS_DIR, IMAGE_VERSION,
                          UPDATE_CC_FIRMWARE_FILE, UPDATE_MOD_OS_FILE, UPDATE_MOD_OS_HERLPER_FILE,
                          DEFAULT_ICON_TEMPLATE, DEFAULT_SETTINGS_TEMPLATE, DEFAULT_ICON_IMAGE,
                          DEFAULT_PEDALBOARD, DEFAULT_SNAPSHOT_NAME, DATA_DIR, KEYS_PATH, USER_FILES_DIR, RECORDINGS_DIR,
                          FAVORITES_JSON_FILE, PREFERENCES_JSON_FILE, USER_ID_JSON_FILE,
                          PATCHSTORAGE_ENABLED, PATCHSTORAGE_API_URL, PATCHSTORAGE_PLATFORM_ID, PATCHSTORAGE_TARGET_ID,
                          PATCHSTORAGE_PEDALBOARD_PLATFORM_ID, PATCHSTORAGE_PEDALBOARD_TAG_ID,
                          PATCHSTORAGE_AUTH_FILE, PATCHSTORAGE_SHARE_CATEGORY_ID, PATCHSTORAGE_SHARE_DEFAULT_TAGS,
                          BLOKAS_ENABLED,
                          FEEDBACK_URL, API_KEY, TONE3000_CLIENT_ID, T3K_ENABLED,
                          DEV_HOST, UNTITLED_PEDALBOARD_NAME, MODEL_CPU, MODEL_TYPE)

from mod import (
    TextFileFlusher, WINDOWS,
    check_environment, jsoncall, safe_json_load,
    get_hardware_descriptor, get_unique_name, os_sync, symbolify,
)
from mod import pedalboard_share
from mod.backup import backup_flags, backup_message
from mod.bank import list_banks, save_banks, remove_pedalboard_from_banks
from mod.controls import ControlsError, board_path, board_paths
from mod.patchstorage_share import PatchstorageClient, PatchstorageError, bump_revision, read_bundle_metadata, read_snapshot_names
from mod.sfzbuilder import (
    AUDIO_EXTENSIONS, SIDECAR_NAME,
    sanitize_filename, unique_filename, list_banks as sfz_list_banks,
    list_bank_samples, list_device_samples, list_usb_samples, create_bank, build_bank,
    load_bank, rename_bank, delete_bank,
)
from mod.session import SESSION
from modtools.utils import (
    kPedalboardInfoUserOnly, kPedalboardInfoFactoryOnly, kPedalboardInfoBoth,
    init as lv2_init, cleanup as lv2_cleanup,
    get_plugin_list, get_all_plugins, get_plugin_info, get_non_cached_plugin_info, get_plugin_info_essentials,
    get_plugin_gui, get_plugin_gui_mini,
    get_all_pedalboards, get_all_user_pedalboard_names, get_pedalboard_info,
    get_jack_buffer_size,
    has_pedalboard_cache, reset_get_all_pedalboards_cache, update_cached_pedalboard_version,
    set_jack_buffer_size, get_jack_sample_rate, set_truebypass_value, set_process_name, reset_xruns
)

try:
    from mod.communication import token
except:
    token = None

# Global webserver state, not part of session
class GlobalWebServerState(object):
    __slots__ = [
        'favorites'
    ]

gState = GlobalWebServerState()
gState.favorites = []

# Cached result of get_all_plugins() / EffectList. Invalidated on plugin install or removal.
_plugins_list_cache = None

def _broken_pedalboard_bundles():
    """Bundles of the pedalboards that are missing at least one of their plugins.

    Returns absolute bundle paths, the form list_banks() compares against.

    This replaces the get_broken_pedalboards() native call. That call loads a
    second LilvWorld and scans every pedalboard on the IOLoop, and it returns
    lilv *URIs* ("file:///.../X.pedalboard/X.ttl") while list_banks() compares
    bundle paths ("/.../X.pedalboard"), so its answer was never matched and the
    filter did nothing. get_all_pedalboards() already computes the same 'broken'
    flag from the plugin list it caches, so ask it instead. Callers that have
    just changed the installed plugins must reset the pedalboard cache first.
    """
    return [pb['bundle'] for pb in get_all_pedalboards(kPedalboardInfoBoth) if pb['broken']]

def mod_squeeze(text):
    return squeeze(text.replace("\\", "\\\\").replace("'", "\\'"))

@gen.coroutine
def install_bundles_in_tmp_dir(options, callback):
    error     = ""
    removed   = []
    installed = []
    bundles   = []
    pluginsWereRemoved = False
    patchstorage_id = None

    for bundle in os.listdir(DOWNLOAD_TMP_DIR):
        tmppath    = os.path.join(DOWNLOAD_TMP_DIR, bundle)
        bundlepath = os.path.join(LV2_PLUGIN_DIR, bundle)

        bundles.append(bundle)

        if os.path.exists(bundlepath):
            resp, data = yield gen.Task(SESSION.host.remove_bundle, bundlepath, True, None)

            # When removing bundles we can ignore the ones that are not loaded
            # It can happen if a previous install failed abruptly
            if not resp and data == "Bundle not loaded":
                resp = True
                data = []

            if resp:
                removed += data
                shutil.rmtree(bundlepath)
            else:
                error = data
                break

        shutil.move(tmppath, bundlepath)
        resp, data = yield gen.Task(SESSION.host.add_bundle, bundlepath)

        if resp:
            installed += data
        else:
            error = data
            # remove bundle that produces errors
            shutil.rmtree(bundlepath)
            break

    for uri in removed:
        if uri not in installed:
            pluginsWereRemoved = True
            try:
                gState.favorites.remove(uri)
            except ValueError:
                pass

    if pluginsWereRemoved:
        # Re-save favorites list
        with open(FAVORITES_JSON_FILE, 'w') as fh:
            json.dump(gState.favorites, fh)

        # Re-save banks. The pedalboard cache must be dropped first: a board that was
        # broken only because its plugin was missing is no longer broken once installed.
        reset_get_all_pedalboards_cache(kPedalboardInfoBoth)
        broken = _broken_pedalboard_bundles()
        if len(broken) > 0:
            list_banks(broken)

    if error or len(installed) == 0:
        msg = error or "No plugins found in bundle"

        # Delete old temp files
        for bundle in os.listdir(DOWNLOAD_TMP_DIR):
            logging.warning('bundle: %s, msg: %s' % (bundle, msg))
            shutil.rmtree(os.path.join(DOWNLOAD_TMP_DIR, bundle))

        resp = {
            'ok'       : False,
            'error'    : msg,
            'removed'  : removed,
            'installed': [],
        }
    else:
        resp = {
            'ok'       : True,
            'removed'  : removed,
            'installed': installed,
            'bundles'  : bundles
        }

    os_sync()
    global _plugins_list_cache
    _plugins_list_cache = None
    callback(resp)

def run_command(args, cwd, callback):
    # The command's exit is awaited on a thread and the callback posted back to the IOLoop.
    # The previous version registered the child's stdout for epoll's HUP event (the raw
    # mask 16): that fires on Linux only, so on macOS and Windows (MOD Desktop) the callback
    # never ran and every request through here, plugin install included, hung for good.
    ioloop = IOLoop.instance()
    proc   = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def wait_for_exit():
        stdout, stderr = proc.communicate()
        if callback is not None:
            ioloop.add_callback(callback, (proc.returncode, stdout, stderr))

    thread = threading.Thread(target=wait_for_exit)
    thread.daemon = True
    thread.start()

def install_package(filename, callback, options=None):
    options = options or {}

    if not os.path.exists(filename):
        callback({
            'ok'       : False,
            'error'    : "Failed to find archive",
            'installed': [],
            'removed'  : [],
        })
        return

    def end_untar_pkgs(resp):
        bundlenames = []
        psid = options.get("psid")

        if psid is not None:
            psversion = options.get("psversion", "0.0")
            config = {"id": int(psid), "revision": str(psversion)}

            try:
                with tarfile.open(filename) as f:
                    bundlenames = f.getnames()
            except tarfile.ReadError as e:
                logging.warning('tar file read error: %s' % str(e))

            for name in bundlenames:
                if not any(s in name for s in ["/", "\\"]) and os.path.isdir(os.path.join(DOWNLOAD_TMP_DIR, name)):
                    json_path = os.path.join(DOWNLOAD_TMP_DIR, name, "patchstorage.json")
                    with open(json_path, 'w', encoding='utf-8') as file:
                        json.dump(config, file, ensure_ascii=False, indent=4)

        os.remove(filename)
        install_bundles_in_tmp_dir(options, callback)
    
    logging.info('Installing: %s' % filename)
    run_command(['tar','zxf', filename], DOWNLOAD_TMP_DIR, end_untar_pkgs)

@gen.coroutine
def restart_services(restartJACK2, restartUI):
    cmd = ["systemctl", "restart"]
    if restartJACK2:
        cmd.append("jack2")
    if restartUI:
        cmd.append("mod-ui")
    yield gen.Task(run_command, cmd, None)
    reset_get_all_pedalboards_cache(kPedalboardInfoBoth)
    lv2_cleanup()
    lv2_init()

def restart_after_restore():
    os_sync()
    subprocess.Popen(["systemctl", "--no-block", "restart", "jack2", "mod-ui"])

@gen.coroutine
def start_restore():
    os_sync()
    yield gen.Task(SESSION.hmi.restore, datatype='boolean')

def _reset_get_all_pedalboards_cache_with_refresh_1():
    get_all_pedalboards(kPedalboardInfoUserOnly)

def _reset_get_all_pedalboards_cache_with_refresh_2():
    get_all_pedalboards(kPedalboardInfoFactoryOnly)
    IOLoop.instance().add_callback(_reset_get_all_pedalboards_cache_with_refresh_1)

def reset_get_all_pedalboards_cache_with_refresh(ptype):
    reset_get_all_pedalboards_cache(ptype)
    IOLoop.instance().add_callback(_reset_get_all_pedalboards_cache_with_refresh_2)

def _read_pedalboard_patchstorage(bundlepath):
    if not bundlepath:
        return None
    path = os.path.join(bundlepath, 'patchstorage.json')
    if not os.path.isfile(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            data = json.load(fh)
        if isinstance(data, dict) and 'id' in data:
            return data
    except Exception as e:
        logging.warning('Failed to read pedalboard patchstorage.json: %s', e)
    return None

def _install_pedalboard_zip(filename, options, callback):
    """Extract a pedalboard zip into LV2_PEDALBOARDS_DIR and stamp patchstorage.json."""
    extract_dir = os.path.join(DOWNLOAD_TMP_DIR, 'pb-install-' + str(uuid4()))
    os.makedirs(extract_dir, exist_ok=True)

    try:
        with zipfile.ZipFile(filename, 'r') as zf:
            zf.extractall(extract_dir)
    except zipfile.BadZipFile as e:
        logging.warning('Bad pedalboard zip: %s', e)
        shutil.rmtree(extract_dir, ignore_errors=True)
        if os.path.exists(filename):
            os.remove(filename)
        callback({'ok': False, 'error': 'Invalid pedalboard zip file'})
        return

    # Find the .pedalboard directory (may be nested one level)
    src_bundle = None
    for root, dirs, files in os.walk(extract_dir):
        for d in dirs:
            if d.endswith('.pedalboard'):
                src_bundle = os.path.join(root, d)
                break
        if src_bundle:
            break

    if src_bundle is None:
        # fallback: single top-level dir with manifest.ttl
        entries = [e for e in os.listdir(extract_dir) if not e.startswith('.')]
        if len(entries) == 1:
            candidate = os.path.join(extract_dir, entries[0])
            if os.path.isdir(candidate) and os.path.isfile(os.path.join(candidate, 'manifest.ttl')):
                src_bundle = candidate

    if src_bundle is None or not os.path.isdir(src_bundle):
        shutil.rmtree(extract_dir, ignore_errors=True)
        if os.path.exists(filename):
            os.remove(filename)
        callback({'ok': False, 'error': 'No pedalboard found in zip'})
        return

    if not os.path.exists(LV2_PEDALBOARDS_DIR):
        os.makedirs(LV2_PEDALBOARDS_DIR)

    bundlename = os.path.basename(src_bundle)
    if not bundlename.endswith('.pedalboard'):
        bundlename = bundlename + '.pedalboard'

    dest_bundle = os.path.join(LV2_PEDALBOARDS_DIR, bundlename)

    # If updating an existing Patchstorage install, replace that bundle
    psid = options.get('psid')
    if psid is not None:
        for pedal in get_all_pedalboards(kPedalboardInfoUserOnly):
            ps = _read_pedalboard_patchstorage(pedal.get('bundle'))
            if ps and str(ps.get('id')) == str(psid):
                dest_bundle = pedal['bundle']
                break

    if os.path.exists(dest_bundle):
        # avoid clobbering unrelated local pedalboards with the same folder name
        existing_ps = _read_pedalboard_patchstorage(dest_bundle)
        if existing_ps is None or (psid is not None and str(existing_ps.get('id')) != str(psid)):
            titlesym = symbolify(os.path.splitext(bundlename)[0])[:16]
            dest_bundle = os.path.join(LV2_PEDALBOARDS_DIR, "%s.pedalboard" % titlesym)
            while os.path.exists(dest_bundle):
                dest_bundle = os.path.join(LV2_PEDALBOARDS_DIR, "%s-%i.pedalboard" % (titlesym, randint(1, 99999)))
        else:
            shutil.rmtree(dest_bundle)

    shutil.move(src_bundle, dest_bundle)

    if psid is not None:
        psversion = options.get('psversion', '0.0')
        config = {'id': int(psid), 'revision': str(psversion)}
        json_path = os.path.join(dest_bundle, 'patchstorage.json')
        with open(json_path, 'w', encoding='utf-8') as fh:
            json.dump(config, fh, ensure_ascii=False, indent=4)

    # Prefer thumbnail.png; fall back to copying screenshot if present
    thumb = os.path.join(dest_bundle, 'thumbnail.png')
    shot = os.path.join(dest_bundle, 'screenshot.png')
    if not os.path.isfile(thumb) and os.path.isfile(shot):
        try:
            shutil.copyfile(shot, thumb)
        except Exception:
            pass

    shutil.rmtree(extract_dir, ignore_errors=True)
    if os.path.exists(filename):
        os.remove(filename)

    reset_get_all_pedalboards_cache_with_refresh(kPedalboardInfoUserOnly)
    callback({
        'ok': True,
        'bundle': dest_bundle,
        'bundles': [dest_bundle],
    })

class TimelessRequestHandler(web.RequestHandler):
    def compute_etag(self):
        return None

    def set_default_headers(self):
        self._headers.pop("Date")

    def should_return_304(self):
        return False

def _html_fingerprint():
    """
    Newest modification time under HTML_DIR, in hex. Static files are cached for a year and
    keyed on "?v=", so this makes the key change whenever the web files do, not only with a
    new OS image.
    """
    newest = 0
    for root, dirs, files in os.walk(HTML_DIR):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != 'node_modules']
        for name in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, name)))
            except OSError:
                pass
    return '%x' % int(newest)

HTML_FINGERPRINT = _html_fingerprint()

class TimelessStaticFileHandler(web.StaticFileHandler):
    def compute_etag(self):
        return None

    def set_default_headers(self):
        self._headers.pop("Date")
        self.set_header("Cache-Control", "public, max-age=31536000")
        self.set_header("Expires", "Mon, 31 Dec 2035 12:00:00 gmt")

    def should_return_304(self):
        return False

    def get_cache_time(self, path, modified, mime_type):
        return 0

    def get_modified_time(self):
        return None

class IslandStaticFileHandler(web.StaticFileHandler):
    """
    Serves html/js/app/, the directory of the islands.

    index.html gives each of its own files a "?v=" query and the server gives
    every static file a cache of one year. An island is different: it loads its
    files with import() and with a <link> that it makes itself, so those files
    carry no query. With a cache of one year the browser keeps an old file --
    or keeps a 404 from a build before the file was there -- and the panel is
    then empty and gives no other sign.

    This handler asks the browser to check each time. The server answers 304 if
    the file did not change, so the cost is one small request for each file.
    """
    def compute_etag(self):
        # The default ETag of Tornado. The browser sends it back and the server
        # answers 304 when the file is the same.
        return web.StaticFileHandler.compute_etag(self)

    def set_extra_headers(self, path):
        # set_extra_headers runs after set_headers, so this value stays.
        self.set_header("Cache-Control", "no-cache")

class JsonRequestHandler(TimelessRequestHandler):
    def write(self, data):
        # FIXME: something is sending strings out, need to investigate what later..
        # it's likely something using write(json.dumps(...))
        # we want to prevent that as it causes issues under Mac OS

        if isinstance(data, (bytes, unicode_type, dict)):
            TimelessRequestHandler.write(self, data)
            self.finish()
            return

        elif data is True:
            data = "true"
            self.set_header("Content-Type", "application/json; charset=UTF-8")

        elif data is False:
            data = "false"
            self.set_header("Content-Type", "application/json; charset=UTF-8")

        # TESTING for data types, remove this later
        #elif not isinstance(data, list):
            #print("=== TESTING: Got new data type for RequestHandler.write():", type(data), "msg:", data)
            #data = json.dumps(data)
            #self.set_header('Content-type', 'application/json')

        else:
            data = json.dumps(data)
            self.set_header("Content-Type", "application/json; charset=UTF-8")

        TimelessRequestHandler.write(self, data)
        self.finish()

class CachedJsonRequestHandler(JsonRequestHandler):
    def set_default_headers(self):
        JsonRequestHandler.set_default_headers(self)
        self.set_header("Cache-Control", "public, max-age=31536000")
        self.set_header("Expires", "Mon, 31 Dec 2035 12:00:00 gmt")

class RemoteRequestHandler(JsonRequestHandler):
    def set_default_headers(self):
        if 'Origin' not in self.request.headers.keys():
            return
        origin = self.request.headers['Origin']
        match  = re.match(r'^(\w+)://([^/]*)/?', origin)
        if match is None:
            return
        protocol, domain = match.groups()
        if protocol not in ("http", "https"):
            return
        if domain not in ("mod.audio", "moddevices.com") and not domain.endswith(".mod.audio") and not domain.endswith(".moddevices.com"):
            return
        self.set_header("Access-Control-Allow-Origin", origin)

class SimpleFileReceiver(JsonRequestHandler):
    @property
    def destination_dir(self):
        raise NotImplementedError

    @classmethod
    def urls(cls, path):
        return [
            (r"/%s/$" % path, cls),
        ]

    @web.asynchronous
    @gen.engine
    def post(self, sessionid=None, chunk_number=None):
        # self.result can be set by subclass in process_file,
        # so that answer will be returned to browser
        self.result = None
        basename = str(uuid4())
        if not os.path.exists(self.destination_dir):
            os.mkdir(self.destination_dir)
        with open(os.path.join(self.destination_dir, basename), 'wb') as fh:
            fh.write(self.request.body)
        yield gen.Task(self.process_file, basename, self.request.headers)
        self.write({
            'ok'    : True,
            'result': self.result
        })

    def process_file(self, basename, headers, callback=lambda:None):
        """to be overriden"""

@web.stream_request_body
class MultiPartFileReceiver(JsonRequestHandler):
    @property
    def destination_dir(self):
        raise NotImplementedError

    @classmethod
    def urls(cls, path):
        return [
            (r"/%s/$" % path, cls),
        ]

    def prepare(self):
        self.basename = "/tmp/" + str(uuid4())
        if not os.path.exists(self.destination_dir):
            os.mkdir(self.destination_dir)
        self.filehandle = open(os.path.join(self.destination_dir, self.basename), 'wb')
        self.filehandle.write(b'')

        if 'expected_size' in self.request.arguments:
            self.request.connection.set_max_body_size(int(self.get_argument('expected_size')))
        else:
            self.request.connection.set_max_body_size(200*1024*1024)

        if 'body_timeout' in self.request.arguments:
            self.request.connection.set_body_timeout(float(self.get_argument('body_timeout')))

    def data_received(self, data):
        self.filehandle.write(data)

    @web.asynchronous
    @gen.engine
    def post(self):
        # self.result can be set by subclass in process_file,
        # so that answer will be returned to browser
        self.result = None
        self.filehandle.flush()
        self.filehandle.close()
        yield gen.Task(self.process_file, self.basename)
        self.write({
            'ok'    : True,
            'result': self.result
        })

    def process_file(self, basename, callback=lambda:None):
        """to be overriden"""

class SystemInfo(JsonRequestHandler):
    def get(self):
        hwdesc = get_hardware_descriptor()
        # os.uname() does not exist on Windows
        uname  = platform.uname()

        if os.path.exists("/etc/mod-release/system"):
            with open("/etc/mod-release/system") as fh:
                sysdate = fh.readline().replace("generated=","").split(" at ",1)[0].strip()
        else:
            sysdate = "Unknown"

        controller = "Unknown"
        if os.path.exists("/etc/mod-release/controller"):
            with open("/etc/mod-release/controller") as fh:
                for line in fh:
                    if line.startswith("revision="):
                        controller = line[len("revision="):].strip()
                        break

        uptime = None
        try:
            with open("/proc/uptime") as fh:
                uptime = int(float(fh.read().split()[0]))
        except (IOError, OSError, ValueError, IndexError):
            pass

        info = {
            "release": IMAGE_VERSION or "Unknown",
            "controller": controller,
            "uptime": uptime,
            "hwname": hwdesc.get('name', "Unknown"),
            "architecture": hwdesc.get('architecture', "Unknown"),
            "cpu": MODEL_CPU or hwdesc.get('cpu', "Unknown"),
            "platform": hwdesc.get('platform', "Unknown"),
            "bin_compat": hwdesc.get('bin-compat', "Unknown"),
            "model": MODEL_TYPE or hwdesc.get('model', "Unknown"),
            "sysdate": sysdate,
            "python": {
                "version" : sys.version
            },
            "uname": {
                "machine": uname.machine,
                "release": uname.release,
                "sysname": uname.system,
                "version": uname.version
            }
        }

        if DESKTOP:
            # a computer has no hardware descriptor, release file or controller:
            # say what it is, what it runs on and what audio setup was started
            info["host"] = hostinfo.collect([os.path.dirname(LV2_PEDALBOARDS_DIR.rstrip('/\\')), DATA_DIR])
            info["host"]["buffer_size"] = get_jack_buffer_size()
            info["host"]["sample_rate"] = get_jack_sample_rate()
            if info["host"]["uptime"] is not None:
                info["uptime"] = info["host"]["uptime"]

        self.write(info)

class SystemPreferences(JsonRequestHandler):
    OPTION_NULL            = 0
    OPTION_FILE_EXISTS     = 1
    OPTION_FILE_NOT_EXISTS = 2
    OPTION_FILE_CONTENTS   = 3

    def __init__(self, application, request, **kwargs):
        JsonRequestHandler.__init__(self, application, request, **kwargs)

        self.prefs = []

        self.make_pref("bluetooth_name", self.OPTION_FILE_CONTENTS, "/data/bluetooth/name", str)
        self.make_pref("jack_buffer_size", self.OPTION_FILE_CONTENTS, "/data/jack-buffer-size", int, 128)
        self.make_pref("jack_mono_copy", self.OPTION_FILE_EXISTS, "/data/jack-mono-copy")
        self.make_pref("jack_sync_mode", self.OPTION_FILE_EXISTS, "/data/jack-sync-mode")
        self.make_pref("separate_spdif_outs", self.OPTION_FILE_EXISTS, "/data/separate-spdif-outs")

        # Optional services
        self.make_pref("service_mod_peakmeter", self.OPTION_FILE_NOT_EXISTS, "/data/disable-mod-peakmeter")
        self.make_pref("service_mod_sdk", self.OPTION_FILE_EXISTS, "/data/enable-mod-sdk")
        self.make_pref("service_netmanager", self.OPTION_FILE_EXISTS, "/data/enable-netmanager")

        # Workarounds
        self.make_pref("autorestart_hmi", self.OPTION_FILE_EXISTS, "/data/autorestart-hmi")

    def make_pref(self, label, otype, data, valtype=None, valdef=None):
        self.prefs.append({
            "label": label,
            "type" : otype,
            "data" : data,
            "valtype": valtype,
            "valdef" : valdef,
        })

    def get(self):
        ret = {}

        for pref in self.prefs:
            if pref['type'] == self.OPTION_FILE_EXISTS:
                val = os.path.exists(pref['data'])

            elif pref['type'] == self.OPTION_FILE_NOT_EXISTS:
                val = not os.path.exists(pref['data'])

            elif pref['type'] == self.OPTION_FILE_CONTENTS:
                if os.path.exists(pref['data']):
                    with open(pref['data'], 'r') as fh:
                        val = fh.read().strip()
                    try:
                        val = pref['valtype'](val)
                    except:
                        val = pref['valdef']
                else:
                    val = pref['valdef']
            else:
                pass

            ret[pref['label']] = val

        self.write(ret)

class SystemExeChange(JsonRequestHandler):
    @gen.coroutine
    def post(self):
        etype = self.get_argument('type')
        finished = False

        if etype == "command":
            cmd = self.get_argument('cmd').split(" ",1)
            if len(cmd) == 1:
                cmd, cdata = cmd[0], ""
            else:
                cmd, cdata = cmd

            if cmd == "reboot":
                yield gen.Task(run_command, ["hmi-reset"], None)
                IOLoop.instance().add_callback(self.reboot)

            elif cmd == "restore":
                IOLoop.instance().add_callback(start_restore)

            elif cmd in ("backup-export", "backup-import"):
                args = ["mod-backup", "backup" if cmd == "backup-export" else "restore"] + backup_flags(cdata)
                resp = yield gen.Task(run_command, args, None)
                ok   = resp[0] == 0
                self.write({
                    'ok'   : ok,
                    'error': backup_message(resp[2]) if not ok else "",
                    'notes': backup_message(resp[2]) if ok else "",
                })
                if ok and cmd == "backup-import":
                    # restart the web interface too: it keeps settings, banks and favorites in memory
                    IOLoop.instance().add_callback(restart_after_restore)
                return

            elif cmd == "backup-info":
                resp = yield gen.Task(run_command, ["mod-backup", "info"], None)
                info = None
                if resp[0] == 0:
                    try:
                        info = json.loads(resp[1].decode("utf-8", errors="ignore"))
                    except ValueError:
                        info = None
                self.write({
                    'ok'   : info is not None,
                    'info' : info,
                    'error': backup_message(resp[2]) if info is None else "",
                })
                return

            else:
                self.write(False)
                return

        elif etype == "filecreate":
            path   = self.get_argument('path')
            create = bool(int(self.get_argument('create')))

            if path not in ("autorestart-hmi",
                            "jack-mono-copy",
                            "jack-sync-mode",
                            "separate-spdif-outs"):
                self.write(False)
                return

            filename = "/data/" + path

            if create:
                foldername = os.path.dirname(filename)
                if not os.path.exists(foldername):
                    os.makedirs(foldername)
                with open(filename, 'wb') as fh:
                    fh.write(b"")
            elif os.path.exists(filename):
                os.remove(filename)

        elif etype == "filewrite":
            path    = self.get_argument('path')
            content = self.get_argument('content').strip()

            if path not in ("bluetooth/name",
                            "jack-buffer-size"):
                self.write(False)
                return

            # the buffer size also has boot-time marker files to keep in sync
            if path == "jack-buffer-size":
                try:
                    size = int(content)
                except ValueError:
                    size = 0
                if size not in get_allowed_buffer_sizes():
                    self.write(False)
                    return
                try:
                    save_jack_buffer_size(size)
                except OSError as ex:
                    logging.error("[webserver] cannot save the buffer size: %s", ex)
                    self.write(False)
                    return
                self.write(True)
                return

            filename = "/data/" + path

            if content:
                foldername = os.path.dirname(filename)
                if not os.path.exists(foldername):
                    os.makedirs(foldername)
                with open(filename, 'w') as fh:
                    fh.write(content)
            elif os.path.exists(filename):
                os.remove(filename)

        elif etype == "service":
            name       = self.get_argument('name')
            enable     = bool(int(self.get_argument('enable')))
            inverted   = bool(int(self.get_argument('inverted')))
            persistent = bool(int(self.get_argument('persistent')))

            if name not in ("hmi-update", "mod-peakmeter", "mod-sdk", "netmanager"):
                self.write(False)
                return

            if inverted:
                checkname = "/data/disable-" + name
            else:
                checkname = "/data/enable-" + name

            if name == "netmanager":
                servicename = "jack-netmanager"
            else:
                servicename = name

            if persistent:
                if enable:
                    with open(checkname, 'wb') as fh:
                        fh.write(b"")
                else:
                    if os.path.exists(checkname):
                        os.remove(checkname)

            if inverted:
                enable = not enable

            if enable:
                if name == "hmi-update":
                    self.write(True)
                    finished = True
                yield gen.Task(run_command, ["systemctl", "start", servicename], None)

            else:
                yield gen.Task(run_command, ["systemctl", "stop", servicename], None)

        if not finished:
            os_sync()
            self.write(True)

    @gen.coroutine
    def reboot(self):
        os_sync()
        yield gen.Task(run_command, ["reboot"], None)

class SystemCleanup(JsonRequestHandler):
    @gen.coroutine
    def post(self):
        banks       = bool(int(self.get_argument('banks')))
        favorites   = bool(int(self.get_argument('favorites')))
        hmiSettings = bool(int(self.get_argument('hmiSettings')))
        licenseKeys = bool(int(self.get_argument('licenseKeys')))
        pedalboards = bool(int(self.get_argument('pedalboards')))
        plugins     = bool(int(self.get_argument('plugins')))

        if hmiSettings and not get_hardware_descriptor().get('hmi_eeprom', False):
            hmiSettings = False

        stuffToDelete = []

        if banks:
            stuffToDelete.append(USER_BANKS_JSON_FILE)

        if favorites:
            stuffToDelete.append(FAVORITES_JSON_FILE)

        if licenseKeys:
            stuffToDelete.append(KEYS_PATH)

        if pedalboards:
            stuffToDelete.append(LV2_PEDALBOARDS_DIR)

        if plugins:
            stuffToDelete.append(LV2_PLUGIN_DIR)

        if not stuffToDelete and not hmiSettings:
            self.write({
                'ok'   : False,
                'error': "Nothing to delete",
            })
            return

        if hmiSettings:
            # NOTE this will desync HMI, but we always restart ourselves at the end
            SESSION.hmi.reset_eeprom(None)
            yield gen.Task(SESSION.hmi.ping)
            yield gen.Task(run_command, ["hmi-reset"], None)

        if plugins:
            yield gen.Task(run_command, ["systemctl", "stop", "jack2"], None)

        yield gen.Task(run_command, ["rm", "-rf"] + stuffToDelete, None)
        os_sync()

        self.write({
            'ok'   : True,
            'error': "",
        })

        restartJACK2 = pedalboards or plugins
        IOLoop.instance().add_callback(restart_services, restartJACK2, True)

class UpdateDownload(MultiPartFileReceiver):
    destination_dir = "/tmp/os-update"

    def process_file(self, basename, callback=lambda:None):
        self.sfr_callback = callback

        # TODO: verify checksum?
        src = os.path.join(self.destination_dir, basename)
        dst = UPDATE_MOD_OS_FILE
        run_command(['mv', src, dst], None, self.move_file_finished)

    def move_file_finished(self, resp):
        os_sync()
        self.result = True
        self.sfr_callback()

class UpdateBegin(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        if not os.path.exists(UPDATE_MOD_OS_FILE):
            self.write(False)
            return

        with open(UPDATE_MOD_OS_HERLPER_FILE, 'wb') as fh:
            fh.write(b"")

        IOLoop.instance().add_callback(start_restore)
        self.write(True)

class ControlChainDownload(SimpleFileReceiver):
    destination_dir = "/tmp/cc-update"

    def process_file(self, basename, callback=lambda:None):
        self.sfr_callback = callback

        # TODO: verify checksum?
        src = os.path.join(self.destination_dir, basename)
        dst = UPDATE_CC_FIRMWARE_FILE
        run_command(['mv', src, dst], None, self.move_file_finished)

    def move_file_finished(self, resp):
        self.result = True
        self.sfr_callback()

class ControlChainCancel(JsonRequestHandler):
    def post(self):
        if not os.path.exists(UPDATE_CC_FIRMWARE_FILE):
            self.write(False)
            return

        os.remove(UPDATE_CC_FIRMWARE_FILE)
        self.write(True)

class EffectInstaller(SimpleFileReceiver):
    destination_dir = DOWNLOAD_TMP_DIR

    @web.asynchronous
    @gen.engine
    def process_file(self, basename, headers, callback=lambda:None):
        options = {}
        
        # TODO: remove this, once a better solution is found
        psids = self.request.headers.get_list("Patchstorage-Item")
        if psids and len(psids) > 0:
            options["psid"] = psids[0]

        psvers = self.request.headers.get_list("Patchstorage-Item-Version")
        if psvers and len(psvers) > 0:
            options["psversion"] = psvers[0]

        def on_finish(resp):
            reset_get_all_pedalboards_cache(kPedalboardInfoBoth)
            self.result = resp
            callback()
        
        install_package(os.path.join(DOWNLOAD_TMP_DIR, basename), on_finish, options)

class EffectBulk(JsonRequestHandler):
    def prepare(self):
        if "application/json" in self.request.headers.get("Content-Type"):
            self.uris = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        else:
            raise web.HTTPError(501, 'Content-Type != "application/json"')

    def post(self):
        result = {}
        for uri in self.uris:
            try:
                info = get_plugin_info(uri)
            except:
                continue
            result[uri] = info

        self.write(result)

class EffectList(JsonRequestHandler):
    def get(self):
        global _plugins_list_cache
        if _plugins_list_cache is None:
            _plugins_list_cache = get_all_plugins()
        self.write(_plugins_list_cache)

class EffectT3KSelect(JsonRequestHandler):
    """This is the select callback handler from tone3k integration"""
    def get(self, instance):
        code = self.get_query_argument('code', default=None)
        state = self.get_query_argument('state', default=None)
        tone_id = int(self.get_query_argument('tone_id', default=0))
        # A non-empty string is truthy, so bool("false") would cancel a
        # successful select. Only the explicit true values count.
        canceled_arg = self.get_query_argument('canceled', default='')
        canceled = str(canceled_arg).lower() in ('1', 'true', 'yes')

        # if state != session.get('t3k_state'):
        #     raise ValueError('State mismatch. Possible CSRF attack.')
        logging.debug(" T3Keffect select callback: %s, code %s, state %s, tone_id %s, canceled %s", instance, code, state, tone_id, canceled)
        if canceled:
            # User exited without selecting a tone.
            # If code is present, you can still exchange it for tokens.
            # If code is absent, the user closed before signing in.
            SESSION.host.msg_callback('t3k-cancel %s' % (instance))
        else:
            # One blob: an OAuth code can contain characters that a
            # space-separated websocket message would split apart.
            payload = b64encode(json.dumps({
                'instance': instance,
                'code': code or '',
                'state': state or '',
                'tone_id': tone_id,
            }).encode('utf-8')).decode('ascii')
            SESSION.host.msg_callback('t3k-tone-selected %s' % payload)

        self.write('')

class SDKEffectInstaller(EffectInstaller):
    def set_default_headers(self):
        if 'Origin' not in self.request.headers.keys():
            return
        origin = self.request.headers['Origin']
        match  = re.match(r'^(\w+)://([^/]*)/?', origin)
        if match is None:
            return
        protocol, domain = match.groups()
        if protocol != "http" and not domain.endswith(":9000") and not domain.endswith(".mod.audio"):
            return
        self.set_header("Access-Control-Allow-Origin", origin)

    @web.asynchronous
    @gen.engine
    def post(self):
        upload   = self.request.files['package'][0]
        filename = os.path.join(DOWNLOAD_TMP_DIR, upload['filename'])

        with open(filename, 'wb') as fh:
            fh.write(b64decode(upload['body']))

        resp = yield gen.Task(install_package, filename)

        if resp['ok']:
            SESSION.msg_callback("rescan " + b64encode(json.dumps(resp).encode("utf-8")).decode("utf-8"))

        self.write(resp)

class SDKEffectUpdater(JsonRequestHandler):
    def set_default_headers(self):
        if 'Origin' not in self.request.headers.keys():
            return
        origin = self.request.headers['Origin']
        match  = re.match(r'^(\w+)://([^/]*)/?', origin)
        if match is None:
            return
        protocol, domain = match.groups()
        if protocol != "http" and not domain.endswith(":9000") and not domain.endswith(".mod.audio"):
            return
        self.set_header("Access-Control-Allow-Origin", origin)

    def post(self):
        bundle = self.get_argument("bundle")
        uri    = self.get_argument("uri")

        ok, error = SESSION.host.refresh_bundle(bundle, uri)
        if not ok:
            self.write({
                'ok'   : False,
                'error': error
            })
            return

        # /effect/list is cached; the plugin's entry is stale after a refresh
        global _plugins_list_cache
        _plugins_list_cache = None

        data = {
            'ok'       : True,
            'removed'  : [uri],
            'installed': [uri],
        }
        SESSION.msg_callback("rescan " + b64encode(json.dumps(data).encode("utf-8")).decode("utf-8"))

        self.write({ 'ok': True })

class EffectResource(TimelessStaticFileHandler):

    def initialize(self):
        # Overrides StaticFileHandler initialize
        pass

    def get(self, path):
        try:
            uri = self.get_argument('uri')
        except:
            return self.shared_resource(path)

        try:
            modgui = get_plugin_gui_mini(uri)
        except:
            raise web.HTTPError(404)

        try:
            root = modgui['resourcesDirectory']
        except:
            raise web.HTTPError(404)

        try:
            super(EffectResource, self).initialize(root)
            return super(EffectResource, self).get(path)
        except web.HTTPError as e:
            if e.status_code != 404:
                raise e
            return self.shared_resource(path)
        except IOError:
            raise web.HTTPError(404)

    def shared_resource(self, path):
        super(EffectResource, self).initialize(os.path.join(HTML_DIR, 'resources'))
        return super(EffectResource, self).get(path)

class EffectImage(TimelessStaticFileHandler):
    def initialize(self):
        uri = self.get_argument('uri')

        try:
            self.modgui = get_plugin_gui_mini(uri)
        except:
            raise web.HTTPError(404)

        try:
            root = self.modgui['resourcesDirectory']
        except:
            raise web.HTTPError(404)

        return TimelessStaticFileHandler.initialize(self, root)

    def parse_url_path(self, image):
        try:
            path = self.modgui[image]
        except:
            path = None

        if path is None or not os.path.exists(path):
            try:
                path = DEFAULT_ICON_IMAGE[image]
            except:
                raise web.HTTPError(404)
            else:
                TimelessStaticFileHandler.initialize(self, os.path.dirname(path))

        return path

class EffectFile(TimelessStaticFileHandler):
    def initialize(self):
        # return custom type directly. The browser will do the parsing
        self.custom_type = None

        uri = self.get_argument('uri')

        try:
            self.modgui = get_plugin_gui(uri)
        except:
            raise web.HTTPError(404)

        try:
            root = self.modgui['resourcesDirectory']
        except:
            raise web.HTTPError(404)

        return TimelessStaticFileHandler.initialize(self, root)

    def parse_url_path(self, prop):
        try:
            if prop == "custom":
                path = self.get_argument('filename')
            else:
                path = self.modgui[prop]
        except:
            raise web.HTTPError(404)

        if prop in ("iconTemplate", "settingsTemplate", "stylesheet", "javascript"):
            self.custom_type = "text/plain; charset=UTF-8"

        elif prop == "custom" and path.endswith(".wasm"):
            self.custom_type = "application/wasm"

        return path

    def get_content_type(self):
        if self.custom_type is not None:
            return self.custom_type
        return TimelessStaticFileHandler.get_content_type(self)

class EffectAdd(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        uri = self.get_argument('uri')
        x   = float(self.request.arguments.get('x', [0])[0])
        y   = float(self.request.arguments.get('y', [0])[0])

        ok = yield gen.Task(SESSION.web_add, instance, uri, x, y)

        if not ok:
            self.write(False)
            return

        try:
            data = get_plugin_info(uri)
        except:
            print("ERROR in webserver.py: get_plugin_info for '%s' failed" % uri)
            raise web.HTTPError(404)

        self.write(data)

class EffectRemove(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        ok = yield gen.Task(SESSION.web_remove, instance)
        self.write(ok)

class EffectGet(CachedJsonRequestHandler):
    def get(self):
        uri = self.get_argument('uri')

        try:
            data = get_plugin_info(uri)
        except:
            print("ERROR in webserver.py: get_plugin_info for '%s' failed" % uri)
            raise web.HTTPError(404)

        self.write(data)

class EffectGetNonCached(JsonRequestHandler):
    def get(self):
        uri = self.get_argument('uri')

        try:
            data = get_non_cached_plugin_info(uri)
        except:
            print("ERROR in webserver.py: get_non_cached_plugin_info for '%s' failed" % uri)
            raise web.HTTPError(404)

        self.write(data)

class EffectConnect(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, port_from, port_to):
        ok = yield gen.Task(SESSION.web_connect, port_from, port_to)
        self.write(ok)

class EffectDisconnect(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, port_from, port_to):
        ok = yield gen.Task(SESSION.web_disconnect, port_from, port_to)
        self.write(ok)

class EffectParameterAddress(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self, port):
        data = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        uri  = data.get('uri', None)

        if uri is None:
            print("ERROR in webserver.py: Attempting to address without an URI")
            raise web.HTTPError(404)

        label   = data.get('label', '---') or '---'
        minimum = float(data['minimum'])
        maximum = float(data['maximum'])
        value   = float(data['value'])
        steps   = int(data.get('steps', 33))
        tempo   = data.get('tempo', False)
        dividers = data.get('dividers', None)
        page = data.get('page', None)
        subpage = data.get('subpage', None)
        coloured = data.get('coloured', None)
        momentary = data.get('momentary', None)
        operational_mode = data.get('operationalMode', None)

        if page is not None:
            page = int(page)
        if subpage is not None:
            subpage = int(subpage)

        ok = yield gen.Task(SESSION.web_parameter_address, port, uri, label, minimum, maximum, value,
                            steps, tempo, dividers, page, subpage, coloured, momentary, operational_mode)

        self.write(ok)
        
class EffectParameterSetPiStomp(JsonRequestHandler):
    @web.asynchronous
    @gen.engine

    def post(self, port):
        data = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        value   = float(data['value'])

        ok = yield gen.Task(SESSION.pi_stomp_parameter_set, port, value)
        self.write(ok)

class EffectParameterGetPiStomp(JsonRequestHandler):
    @web.asynchronous
    @gen.engine

    def get(self, port):
        value = SESSION.host.pi_stomp_param_get(port)
        self.write(value)

class EffectPresetLoad(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        uri = self.get_argument('uri')

        abort_catcher = SESSION.host.abort_previous_loading_progress("web EffectPresetLoad")
        SESSION.host.mark_edited(True)
        ok = yield gen.Task(SESSION.host.preset_load_gen_helper, instance, uri, False, abort_catcher)

        if not ok:
            self.write(False)
            return
        if not SESSION.hmi.initialized:
            self.write(True)
            return

        instance_id = SESSION.host.mapper.get_id_without_creating(instance)
        data = SESSION.host.addressings.get_presets_as_options(instance_id)
        value, maximum, options, spreset = data

        try:
            ok = yield gen.with_timeout(timedelta(seconds=10),
                                        gen.Task(SESSION.host.paramhmi_set, instance, ":presets", value))
        except gen.TimeoutError:
            self.write(False)
        else:
            self.write(ok)

class EffectParameterSet(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        if not SESSION.hmi.initialized:
            self.write(True)
            return
        data = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        symbol, instance, portsymbol, value = data.rsplit("/",3)
        try:
            ok = yield gen.with_timeout(timedelta(seconds=5),
                                        gen.Task(SESSION.host.paramhmi_set, instance, portsymbol, value))
        except gen.TimeoutError:
            self.write(False)
        else:
            self.write(True)

class EffectPresetSaveNew(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        name = self.get_argument('name')
        resp = yield gen.Task(SESSION.host.preset_save_new, instance, name)
        try:
            yield gen.Task(SESSION.readdress_presets, instance)
        except Exception as e:
            logging.exception(e)
        self.write(resp)

class EffectPresetSaveReplace(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        uri    = self.get_argument('uri')
        bundle = self.get_argument('bundle')
        name   = self.get_argument('name')
        resp   = yield gen.Task(SESSION.host.preset_save_replace, instance, uri, bundle, name)
        try:
            yield gen.Task(SESSION.readdress_presets, instance)
        except Exception as e:
            logging.exception(e)
        self.write(resp)

class EffectPresetDelete(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        uri    = self.get_argument('uri')
        bundle = self.get_argument('bundle')
        ok     = yield gen.Task(SESSION.host.preset_delete, instance, uri, bundle)
        try:
            yield gen.Task(SESSION.readdress_presets, instance)
        except Exception as e:
            logging.exception(e)
        self.write(ok)

class EffectPresetExport(TimelessRequestHandler):
    # Developer Mode (always on MOD Desktop): current plugin state as a .modpreset download
    @web.asynchronous
    @gen.engine
    def get(self, instance):
        name = self.get_argument('name', "")
        resp = yield gen.Task(SESSION.host.preset_export, instance, name)

        if not resp['ok']:
            self.set_status(500)
            self.set_header("Content-Type", "text/plain; charset=UTF-8")
            self.write(resp['error'])
            self.finish()
            return

        self.set_header("Content-Type", "application/octet-stream")
        self.set_header("Content-Disposition", 'attachment; filename="%s"' % resp['filename'])
        self.set_header("X-Modpreset-Filename", resp['filename'])
        self.set_header("X-Modpreset-Left-Out", str(len(resp['left_out'])))
        self.set_header("Cache-Control", "no-store")
        self.write(resp['data'])
        self.finish()

class EffectPresetImport(JsonRequestHandler):
    # Developer Mode (always on MOD Desktop): body = the .modpreset file
    @web.asynchronous
    @gen.engine
    def post(self, instance):
        resp = yield gen.Task(SESSION.host.preset_import, instance, self.request.body)
        if resp['ok']:
            try:
                yield gen.Task(SESSION.readdress_presets, instance)
            except Exception as e:
                logging.exception(e)
        self.write(resp)

class RemotePedalboardWebSocket(websocket.WebSocketHandler):
    def check_origin(self, origin):
        match = re.match(r'^(\w+)://([^/]*)/?', origin)
        if match is None:
            return False
        protocol, domain = match.groups()
        if protocol not in ("http", "https"):
            return False
        if domain not in ("mod.audio", "moddevices.com") and not domain.endswith(".mod.audio") and not domain.endswith(".moddevices.com"):
            return False
        return True

    def on_message(self, pedalboard_id):
        if len(SESSION.websockets) == 0:
            self.write_message("false")
            return

        SESSION.websockets[0].write_message("load-pb-remote " + pedalboard_id)
        self.write_message("true")
        self.close()

class RemotePluginWebSocket(websocket.WebSocketHandler):
    def check_origin(self, origin):
        match = re.match(r'^(\w+)://([^/]*)/?', origin)
        if match is None:
            return False
        protocol, domain = match.groups()
        if protocol not in ("http", "https"):
            return False
        if domain != "localhost:8010" and domain != "mod.audio" and not domain.endswith(".mod.audio"):
            return False
        return True

    @gen.coroutine
    def on_message(self, package):
        if not package:
            hwdesc = get_hardware_descriptor()
            self.write_message(json.dumps({
                'bin-compat': hwdesc.get('bin-compat', "Unknown"),
                'platform': hwdesc.get('platform', "Unknown"),
                'version': IMAGE_VERSION,
            }))
            return

        filename = os.path.join(DOWNLOAD_TMP_DIR, "remote.tar.gz")

        with open(filename, 'wb') as fh:
            fh.write(b64decode(package))

        resp = yield gen.Task(install_package, filename)

        if resp['ok']:
            SESSION.msg_callback("rescan " + b64encode(json.dumps(resp).encode("utf-8")).decode("utf-8"))

        self.write_message(json.dumps(resp))

class ServerWebSocket(websocket.WebSocketHandler):
    @gen.coroutine
    def open(self):
        print("websocket open")
        self.set_nodelay(True)
        yield gen.Task(SESSION.websocket_opened, self)

    @gen.coroutine
    def on_close(self):
        print("websocket close")
        yield gen.Task(SESSION.websocket_closed, self)

    def on_message(self, message):
        if message == "pong":
            return

        data = message.split(" ",1)
        cmd  = data[0]

        if cmd == "data_ready":
            counter = int(data[1])
            SESSION.ws_data_ready(counter, self)
            return

        elif cmd == "client_hidden":
            print("[ws] client_hidden from %s" % self.request.remote_ip, flush=True)
            self._is_background = True
            return

        elif cmd == "client_visible":
            print("[ws] client_visible from %s" % self.request.remote_ip, flush=True)
            self._is_background = False
            self._meter_ready = True
            return

        elif cmd == "client_hello":
            SESSION.ws_client_hello(data[1], self)

        elif cmd == "controls_reply":
            SESSION.controls.replied(self, data[1])

        elif cmd == "controls_changed":
            SESSION.ws_controls_changed(data[1], self)

        elif cmd == "param_set":
            data  = data[1].split(" ",2)
            port  = data[0]
            value = float(data[1])
            SESSION.ws_parameter_set(port, value, self)

        elif cmd == "patch_get":
            data = data[1].split(" ",2)
            inst = data[0]
            uri  = data[1]
            SESSION.ws_patch_get(inst, uri, self)

        elif cmd == "patch_set":
            data  = data[1].split(" ",3)
            inst  = data[0]
            uri   = data[1]
            vtype = data[2]
            value = data[3]
            SESSION.ws_patch_set(inst, uri, vtype, value, self)

        elif cmd == "plugin_pos":
            data = data[1].split(" ",3)
            inst = data[0]
            x    = float(data[1])
            y    = float(data[2])
            SESSION.ws_plugin_position(inst, x, y, self)

        elif cmd == "plugin_label":
            data = data[1].split(" ",2)
            inst = data[0]
            label = data[1].replace("_", " ")
            SESSION.ws_plugin_label(inst, label, self)

        elif cmd == "performance_plugin_visibility":
            data = data[1].split(" ",2)
            inst = data[0]
            visible = True if data[1] == "1" else False
            SESSION.ws_performance_plugin_visibility(inst, visible, self)

        elif cmd == "performance_plugin_index":
            data = data[1].split(" ",2)
            inst = data[0]
            index = int(data[1])
            SESSION.ws_performance_plugin_index(inst, index, self)

        elif cmd == "pb_size":
            data   = data[1].split(" ",2)
            width  = int(float(data[0]))
            height = int(float(data[1]))
            SESSION.ws_pedalboard_size(width, height)

        elif cmd == "link_enable":
            SESSION.host.set_link_enabled()

        elif cmd == "midi_clock_slave_enable":
            SESSION.host.set_midi_clock_slave_enabled()

        elif cmd == "set_internal_transport_source":
            SESSION.host.set_internal_transport_source()

        elif cmd == "transport-bpb":
            bpb = float(data[1])
            SESSION.host.set_transport_bpb(bpb, True, True, False, False)
            SESSION.msg_callback_broadcast(
                "transport %i %f %f %s" % (SESSION.host.transport_rolling,
                                           SESSION.host.transport_bpb,
                                           SESSION.host.transport_bpm,
                                           SESSION.host.transport_sync), self)

        elif cmd == "transport-bpm":
            bpm = float(data[1])
            SESSION.host.set_transport_bpm(bpm, True, True, False, False)
            SESSION.msg_callback_broadcast(
                "transport %i %f %f %s" % (SESSION.host.transport_rolling,
                                           SESSION.host.transport_bpb,
                                           SESSION.host.transport_bpm,
                                           SESSION.host.transport_sync), self)

        elif cmd == "transport-rolling":
            rolling = bool(int(data[1]))
            SESSION.host.set_transport_rolling(rolling, True, True, False, False)
            SESSION.msg_callback_broadcast(
                "transport %i %f %f %s" % (SESSION.host.transport_rolling,
                                           SESSION.host.transport_bpb,
                                           SESSION.host.transport_bpm,
                                           SESSION.host.transport_sync), self)

        elif cmd == "show_external_ui":
            inst = data[1]
            SESSION.ws_show_external_ui(inst)

        else:
            print("Unexpected command received over websocket")

class ControlsHandler(JsonRequestHandler):
    """What each footswitch, knob and pedal does. pi-Stomp answers, see mod/controls.py."""
    @gen.coroutine
    def ask(self, **request):
        try:
            reply = yield SESSION.controls.request(request)
        except ControlsError as e:
            self.refuse(e)
            return
        self.set_header("Cache-Control", "no-store")
        self.write(reply)

    def refuse(self, error):
        self.set_status(error.status)
        self.write({'error': str(error)})

    def where(self, scope, bundlepath):
        if scope == "device":
            return {'scope': scope}
        if scope != "pedalboard":
            raise ControlsError(400, "Unknown scope")
        return {'scope': scope, 'bundle': board_path(bundlepath, LV2_PEDALBOARDS_DIR)}

class ControlsModel(ControlsHandler):
    @gen.coroutine
    def get(self):
        try:
            where = self.where(self.get_argument('scope'), self.get_argument('bundlepath', ''))
        except ControlsError as e:
            self.refuse(e)
            return
        yield self.ask(op="get", **where)

class ControlsSave(ControlsHandler):
    # a null value removes the setting
    @gen.coroutine
    def post(self):
        try:
            data = json.loads(self.request.body.decode("utf-8"))
            request = dict((k, data[k]) for k in ('control', 'gesture', 'value', 'revision'))
            where = self.where(data['scope'], data.get('bundlepath') or '')
        except ControlsError as e:
            self.refuse(e)
            return
        except (ValueError, KeyError, TypeError, AttributeError):
            self.refuse(ControlsError(400, "Bad request"))
            return
        request.update(where)
        yield self.ask(op="save", **request)

class ControlsSummary(ControlsHandler):
    @gen.coroutine
    def get(self):
        yield self.ask(op="summary", bundles=board_paths(LV2_PEDALBOARDS_DIR))

class PackageUninstall(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        bundles = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        error   = ""
        removed = []

        print("asked to remove these:", bundles)

        for bundlepath in bundles:
            if os.path.exists(bundlepath) and os.path.isdir(bundlepath):
                if not os.path.abspath(bundlepath).startswith(LV2_PLUGIN_DIR):
                    error = "bundlepath '{}' is not in LV2_PATH".format(bundlepath)
                    break

                resp, data = yield gen.Task(SESSION.host.remove_bundle, bundlepath, True, None)

                if resp:
                    removed += data
                    shutil.rmtree(bundlepath)
                else:
                    error = data
                    break
            else:
                print("bundlepath is non-existent:", bundlepath)

        if error:
            resp = {
                'ok'     : False,
                'error'  : error,
                'removed': removed,
            }
        elif len(removed) == 0:
            resp = {
                'ok'     : False,
                'error'  : "No plugins found",
                'removed': [],
            }
        else:
            resp = {
                'ok'     : True,
                'removed': removed,
            }

        if len(removed) > 0:
            # Re-save banks, as pedalboards might contain the removed plugins.
            # Drop the cache first: 'broken' is computed from the installed plugins.
            reset_get_all_pedalboards_cache(kPedalboardInfoBoth)
            broken = _broken_pedalboard_bundles()
            if len(broken) > 0:
                list_banks(broken)
            global _plugins_list_cache
            _plugins_list_cache = None

        self.write(resp)

class PedalboardList(JsonRequestHandler):
    def get(self):
        allpedals = get_all_pedalboards(kPedalboardInfoBoth)
        # FIXME deal with this on C++ side
        default_pb = next((p for p in allpedals if p['bundle'] == DEFAULT_PEDALBOARD), None)
        if default_pb:
            default_pb['title'] = "Default"
            default_pb['broken'] = False
        for pedal in allpedals:
            ps = _read_pedalboard_patchstorage(pedal.get('bundle'))
            if ps:
                pedal['patchstorage'] = ps
        self.write(allpedals)

class PedalboardCurrent(JsonRequestHandler):
    def get(self):
        self.write(SESSION.host.pedalboard_path)
        #self.write(get_all_pedalboards())

class PedalboardSave(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        title = self.get_argument('title')
        asNew = bool(int(self.get_argument('asNew')))

        def saved_cb(ok, bundlepath, newTitle):
            self.write({
                'ok'        : bundlepath is not None,
                'bundlepath': bundlepath,
                'title'     : newTitle or title,
            })

        bundlepath, newTitle = SESSION.web_save_pedalboard(title, asNew, saved_cb)

        if newTitle:
            reset_get_all_pedalboards_cache_with_refresh(kPedalboardInfoUserOnly)
        else:
            update_cached_pedalboard_version(bundlepath)

class PedalboardPackBundle(TimelessRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        # ~/.pedalboards/name.pedalboard/
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        # ~/.pedalboards/
        parentpath = os.path.abspath(os.path.join(bundlepath, ".."))
        # name.pedalboard
        bundlename = os.path.basename(bundlepath)
        # /tmp/*
        tmpdir   = "/tmp"
        tmpstep1 = os.path.join(tmpdir, "pedalboard.tar.gz")

        # local usage
        ioloop = IOLoop.instance()

        # save variable locally, used across callbacks
        self.proc = None

        # final callback
        def end_procs(tmpfile):
            with open(tmpfile, 'rb') as fh:
                self.write(fh.read())
            self.finish()
            os.remove(tmpfile)

        # callback for pedalboard packing
        def end_proc1(fileno, event):
            if self.proc.poll() is None:
                return
            ioloop.remove_handler(fileno)
            end_procs(tmpstep1)

        # start packing pedalboard
        self.proc = subprocess.Popen(['tar', 'chzf', tmpstep1, bundlename],
                                     cwd=parentpath,
                                     stdout=subprocess.PIPE)
        ioloop.add_handler(self.proc.stdout.fileno(), end_proc1, 16)

class PedalboardLoadBundle(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        bundlepath = os.path.abspath(self.get_argument("bundlepath"))

        try:
            isDefault = bool(int(self.get_argument("isDefault")))
        except:
            isDefault = False

        if os.path.exists(bundlepath):
            name = SESSION.load_pedalboard(bundlepath, isDefault)
        else:
            name = None

        self.write({
            'ok':   name is not None,
            'name': name or ""
        })

        if not has_pedalboard_cache():
            IOLoop.instance().add_callback(_reset_get_all_pedalboards_cache_with_refresh_2)

class PedalboardLoadRemote(RemoteRequestHandler):
    def post(self, pedalboard_id):
        if len(SESSION.websockets) == 0:
            self.write(False)
            return

        if pedalboard_id[0] == '/':
            pedalboard_id = pedalboard_id[1:]

        SESSION.websockets[0].write_message("load-pb-remote " + pedalboard_id)
        self.write(True)

class PedalboardLoadWeb(SimpleFileReceiver):
    destination_dir = "/tmp/pedalboards"

    @web.asynchronous
    @gen.engine
    def process_file(self, basename, callback=lambda:None):
        filename = os.path.join(self.destination_dir, basename)

        if not os.path.exists(filename):
            callback()
            return

        if not os.path.exists(self.destination_dir):
            os.mkdir(self.destination_dir)

        # FIXME - don't use external tools!
        tar_output = subprocess.getoutput('env LANG=C tar -xvf "%s" -C "%s"' % (filename, self.destination_dir))
        bundlepath = os.path.join(self.destination_dir, tar_output.strip().split("\n", 1)[0])
        bundlepath = os.path.abspath(bundlepath)

        if not os.path.exists(bundlepath):
            raise IOError(bundlepath)

        SESSION.load_pedalboard(bundlepath, False)

        os.remove(filename)
        callback()

# Pedalboard files (.modpedalboard): Export / Import in the Pedalboards Library.
# Shown with Developer Mode, always on MOD Desktop.
PEDALBOARD_IMPORT_DIR = os.path.join(tempfile.gettempdir(), "mod-pedalboard-import")
PEDALBOARD_IMPORTS = {}

def pedalboard_file_plugins(bundlepath):
    "Plugins of a pedalboard bundle as [{uri, minorVersion, microVersion}], one entry per URI."
    plugins = []
    seen = set()
    for plugin in get_pedalboard_info(bundlepath).get('plugins', []):
        uri = plugin.get('uri')
        if not uri or uri in seen:
            continue
        seen.add(uri)
        plugins.append({
            'uri': uri,
            'minorVersion': plugin.get('minorVersion', 0),
            'microVersion': plugin.get('microVersion', 0),
        })
    return plugins

def pedalboard_file_name(title):
    name = re.sub(r'[^A-Za-z0-9 _.()-]', '', title).strip(" .") or "pedalboard"
    return name[:64] + pedalboard_share.EXTENSION

class PedalboardFileExport(TimelessRequestHandler):
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        allowed = any(bundlepath.startswith(os.path.abspath(d) + os.sep)
                      for d in (LV2_PEDALBOARDS_DIR, LV2_FACTORY_PEDALBOARDS_DIR))

        try:
            if not allowed or not os.path.isdir(bundlepath):
                raise pedalboard_share.PedalboardFileError("Pedalboard not found")
            try:
                info = get_pedalboard_info(bundlepath)
            except Exception:
                raise pedalboard_share.PedalboardFileError("This pedalboard cannot be read")
            title  = info.get('title') or os.path.basename(bundlepath).rsplit(".", 1)[0]
            files  = pedalboard_share.find_user_files(bundlepath, USER_FILES_DIR)
            header = pedalboard_share.make_header(title,
                                                  pedalboard_file_plugins(bundlepath),
                                                  files,
                                                  IMAGE_VERSION or ("desktop" if DESKTOP else ""),
                                                  "desktop" if DESKTOP else (MODEL_TYPE or ""))
            header['user_files_dir'] = USER_FILES_DIR
            data = pedalboard_share.pack(bundlepath, header)
        except pedalboard_share.PedalboardFileError as e:
            self.set_status(500)
            self.set_header("Content-Type", "text/plain; charset=UTF-8")
            self.write(str(e))
            return
        except Exception as e:
            logging.exception(e)
            self.set_status(500)
            self.set_header("Content-Type", "text/plain; charset=UTF-8")
            self.write("Could not export the pedalboard")
            return

        filename = pedalboard_file_name(title)
        self.set_header("Content-Type", "application/octet-stream")
        self.set_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.set_header("X-Modpedalboard-Filename", filename)
        self.set_header("X-Modpedalboard-Files", str(len(files)))
        self.set_header("Cache-Control", "no-store")
        self.write(data)

class PedalboardFileImport(JsonRequestHandler):
    # body = the .modpedalboard file. Unpacks and checks it, nothing is loaded yet.
    def post(self):
        shutil.rmtree(PEDALBOARD_IMPORT_DIR, True)
        PEDALBOARD_IMPORTS.clear()

        token   = uuid4().hex
        destdir = os.path.join(PEDALBOARD_IMPORT_DIR, token)

        try:
            os.makedirs(destdir)
            header, bundlepath = pedalboard_share.unpack(self.request.body, destdir)
            pedalboard_share.relocate_user_files(bundlepath, header.get('user_files_dir'), USER_FILES_DIR)
            try:
                info    = get_pedalboard_info(bundlepath)
                plugins = pedalboard_file_plugins(bundlepath)
            except Exception:
                raise pedalboard_share.PedalboardFileError("This pedalboard file is damaged")
        except pedalboard_share.PedalboardFileError as e:
            shutil.rmtree(destdir, True)
            self.write({'ok': False, 'error': str(e)})
            return
        except Exception as e:
            logging.exception(e)
            shutil.rmtree(destdir, True)
            self.write({'ok': False, 'error': "Could not read the pedalboard file"})
            return

        missing_plugins = [p['uri'] for p in plugins if get_plugin_info_essentials(p['uri']).get('error', False)]
        missing_files   = [f for f in header['files'] if isinstance(f, str) and
                           not os.path.exists(os.path.join(USER_FILES_DIR, *f.split("/")))]

        PEDALBOARD_IMPORTS[token] = bundlepath
        self.write({
            'ok'            : True,
            'token'         : token,
            'title'         : info.get('title') or header['title'],
            'plugins'       : plugins,
            'missingPlugins': missing_plugins,
            'missingFiles'  : missing_files,
            'platform'      : header.get('platform', ""),
            'osVersion'     : header.get('os_version', ""),
        })

class PedalboardFileLoad(JsonRequestHandler):
    # loads a checked import as an unsaved pedalboard (the page resets the current one first)
    def post(self):
        bundlepath = PEDALBOARD_IMPORTS.get(self.get_argument('token'), None)
        if bundlepath is None or not os.path.isdir(bundlepath):
            self.write({'ok': False, 'error': "The imported pedalboard is no longer available, please import it again"})
            return
        try:
            title = SESSION.load_pedalboard(bundlepath, False)
        except Exception as e:
            logging.exception(e)
            self.write({'ok': False, 'error': "Could not load the pedalboard"})
            return
        self.write({'ok': True, 'title': title})

class PedalboardInstaller(SimpleFileReceiver):
    destination_dir = DOWNLOAD_TMP_DIR

    @web.asynchronous
    @gen.engine
    def process_file(self, basename, headers, callback=lambda:None):
        options = {}

        psids = self.request.headers.get_list("Patchstorage-Item")
        if psids and len(psids) > 0:
            options["psid"] = psids[0]

        psvers = self.request.headers.get_list("Patchstorage-Item-Version")
        if psvers and len(psvers) > 0:
            options["psversion"] = psvers[0]

        def on_finish(resp):
            self.result = resp
            callback()

        _install_pedalboard_zip(os.path.join(DOWNLOAD_TMP_DIR, basename), options, on_finish)

PATCHSTORAGE_EXECUTOR = ThreadPoolExecutor(max_workers=2)
PATCHSTORAGE_CLIENT = PatchstorageClient(
    re.sub(r'/patches/?$', '', PATCHSTORAGE_API_URL),
    PATCHSTORAGE_AUTH_FILE,
    PATCHSTORAGE_PEDALBOARD_PLATFORM_ID,
    PATCHSTORAGE_SHARE_CATEGORY_ID,
    'pi-Stomp mod-ui/%s' % (IMAGE_VERSION or 'dev'),
)

def _shareable_bundle(bundlepath):
    """Only user pedalboards can be shared; returns the real path or None."""
    userdir = os.path.realpath(LV2_PEDALBOARDS_DIR)
    bundlepath = os.path.realpath(bundlepath)
    if not bundlepath.startswith(userdir + os.sep) or not os.path.isfile(os.path.join(bundlepath, 'manifest.ttl')):
        return None
    return bundlepath

class PatchstorageAuth(JsonRequestHandler):
    def get(self):
        self.write(PATCHSTORAGE_CLIENT.status())

class PatchstorageLogin(JsonRequestHandler):
    @gen.coroutine
    def post(self):
        username = self.get_argument('username', '').strip()
        password = self.get_argument('password', '')
        if not username or not password:
            self.write({'ok': False, 'error': 'Enter your Patchstorage username and password'})
            return
        try:
            status = yield PATCHSTORAGE_EXECUTOR.submit(PATCHSTORAGE_CLIENT.login, username, password)
        except PatchstorageError as e:
            self.write({'ok': False, 'error': e.message})
            return
        status['ok'] = True
        self.write(status)

class PatchstorageLogout(JsonRequestHandler):
    def post(self):
        PATCHSTORAGE_CLIENT.logout()
        self.write({'ok': True})

class PatchstorageShareInfo(JsonRequestHandler):
    @gen.coroutine
    def get(self):
        bundlepath = _shareable_bundle(self.get_argument('bundlepath'))
        if bundlepath is None:
            self.write({'ok': False, 'error': 'Only your own saved pedalboards can be shared'})
            return

        try:
            info = get_pedalboard_info(bundlepath)
        except Exception:
            self.write({'ok': False, 'error': 'Cannot read this pedalboard'})
            return

        plugins = []
        for plugin in info.get('plugins', []):
            try:
                name = get_plugin_info(plugin['uri'])['name']
            except Exception:
                name = plugin['uri']
            if name not in plugins:
                plugins.append(name)

        resp = {
            'ok': True,
            'auth': PATCHSTORAGE_CLIENT.status(),
            'title': info.get('title') or os.path.splitext(os.path.basename(bundlepath))[0],
            'plugins': plugins,
            'snapshots': read_snapshot_names(bundlepath),
            'default_tags': [t.strip() for t in PATCHSTORAGE_SHARE_DEFAULT_TAGS.split(',') if t.strip()],
            'has_screenshot': os.path.isfile(os.path.join(bundlepath, 'screenshot.png')),
            'patch': None,
        }

        meta = read_bundle_metadata(bundlepath)
        if meta is not None:
            try:
                patch = yield PATCHSTORAGE_EXECUTOR.submit(PATCHSTORAGE_CLIENT.get_patch, meta['id'])
            except PatchstorageError as e:
                logging.warning('[patchstorage] pedalboard %s points at patch %s: %s', bundlepath, meta['id'], e.message)
                patch = None
            if patch and patch.get('id'):
                resp['patch'] = {
                    'id': patch['id'],
                    'url': patch.get('url'),
                    'title': patch.get('title'),
                    'content': patch.get('content'),
                    'revision': patch.get('revision'),
                    'next_revision': bump_revision(patch.get('revision')),
                    'tags': [t['name'] for t in patch.get('tags') or []],
                    'preview_url': patch.get('preview_url') or '',
                    'license': (patch.get('license') or {}).get('id'),
                    'state': (patch.get('state') or {}).get('id'),
                    'author': (patch.get('author') or {}).get('name'),
                    'owned': PATCHSTORAGE_CLIENT.owns(patch),
                }

        self.write(resp)

class PatchstorageShare(JsonRequestHandler):
    @gen.coroutine
    def post(self):
        bundlepath = _shareable_bundle(self.get_argument('bundlepath'))
        if bundlepath is None:
            self.write({'ok': False, 'error': 'Only your own saved pedalboards can be shared'})
            return

        if self.get_argument('confirm', '') != '1':
            self.write({'ok': False, 'error': 'Please confirm that you have the rights to share this content'})
            return

        patch_id = None
        if self.get_argument('mode', 'new') == 'update':
            meta = read_bundle_metadata(bundlepath)
            if meta is None:
                self.write({'ok': False, 'error': 'This pedalboard has not been shared before'})
                return
            patch_id = int(meta['id'])

        fields = {
            'title': self.get_argument('title', ''),
            'content': self.get_argument('content', ''),
            'revision': self.get_argument('revision', ''),
            'tags': self.get_argument('tags', '').split(','),
            'preview_url': self.get_argument('preview_url', ''),
            'license': self.get_argument('license', None),
            'state': self.get_argument('state', None),
        }
        artwork = self.request.files.get('artwork')
        artwork = artwork[0]['body'] if artwork else None

        try:
            result = yield PATCHSTORAGE_EXECUTOR.submit(PATCHSTORAGE_CLIENT.share, bundlepath, fields, patch_id, artwork)
        except PatchstorageError as e:
            self.write({'ok': False, 'error': e.message, 'auth_required': e.auth_required})
            return
        except Exception as e:
            logging.exception('[patchstorage] share failed')
            self.write({'ok': False, 'error': 'Sharing failed: %s' % e})
            return

        reset_get_all_pedalboards_cache_with_refresh(kPedalboardInfoUserOnly)
        result['ok'] = True
        self.write(result)

class PedalboardFactoryCopy(JsonRequestHandler):
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        title = self.get_argument('title')

        if not os.path.exists(bundlepath):
            self.write(False)
            return

        newtitle = get_unique_name(title, get_all_user_pedalboard_names()) or title
        titlesym = symbolify(newtitle)[:16]

        newbundlepath = os.path.join(LV2_PEDALBOARDS_DIR, "%s.pedalboard" % titlesym)

        while os.path.exists(newbundlepath):
            newbundlepath = os.path.join(LV2_PEDALBOARDS_DIR, "%s-%i.pedalboard" % (titlesym, randint(1,99999)))

        shutil.copytree(bundlepath, newbundlepath)

        # this is surely not the best way to do this, but it is the fastest
        os.system('sed -i -e \'s/doap:name "%s"/doap:name "%s"/\' %s/*.ttl' % (title, newtitle, newbundlepath))

        reset_get_all_pedalboards_cache_with_refresh(kPedalboardInfoUserOnly)

        pedalboard = get_pedalboard_info(newbundlepath)
        pedalboard['bundlepath'] = newbundlepath
        pedalboard['title'] = newtitle
        self.write(pedalboard)

class PedalboardInfo(JsonRequestHandler):
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        info = get_pedalboard_info(bundlepath)
        host = SESSION.host
        # The loaded board may predate pedal:instanceNumber; report mod-host's live ids.
        if host.pedalboard_path and os.path.realpath(bundlepath) == os.path.realpath(host.pedalboard_path):
            live = {pluginData['instance']: instance_id for instance_id, pluginData in host.plugins.items()}
            for plugin in info.get('plugins', []):
                instance_id = live.get('/graph/%s' % plugin['instance'].lstrip('/'))
                if instance_id is not None:
                    plugin['instanceNumber'] = instance_id
        self.write(info)

class PedalboardRemove(JsonRequestHandler):
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))

        if not os.path.exists(bundlepath):
            self.write(False)
            return

        shutil.rmtree(bundlepath)
        remove_pedalboard_from_banks(bundlepath)
        reset_get_all_pedalboards_cache_with_refresh(kPedalboardInfoUserOnly)
        self.write(True)

class PedalboardImage(TimelessStaticFileHandler):
    def initialize(self):
        root = self.get_argument('bundlepath')
        return TimelessStaticFileHandler.initialize(self, root)

    def parse_url_path(self, image):
        return os.path.join(self.root, "%s.png" % image)

class PedalboardImageGenerate(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        ok, ctime  = yield gen.Task(SESSION.screenshot_generator.schedule_screenshot, bundlepath)
        self.write({
            'ok'   : ok,
            'ctime': "%.1f" % ctime,
        })

class PedalboardImageCheck(CachedJsonRequestHandler):
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        ret, ctime = SESSION.screenshot_generator.check_screenshot(bundlepath)
        self.write({
            'status': ret,
            'ctime' : "%.1f" % ctime,
        })

class PedalboardImageWait(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        bundlepath = os.path.abspath(self.get_argument('bundlepath'))
        ok, ctime  = yield gen.Task(SESSION.screenshot_generator.wait_for_pending_jobs, bundlepath)
        self.write({
            'ok'   : ok,
            'ctime': "%.1f" % ctime,
        })

class PedalboardTeleports(JsonRequestHandler):
    def post(self):
        # Drawing state for the web ui: which cables are drawn split, and the names of the
        # outputs they leave. Held by the session so that a save from anywhere writes the
        # current map rather than whatever the browser last sent along with a save.
        try:
            data = json.loads(self.get_argument('teleports', ''))
        except ValueError:
            self.write(False)
            return
        try:
            # default rather than a bare get_argument: a missing argument raises
            # MissingArgumentError, an HTTPError, which the except below would not catch
            pbgen = int(self.get_argument('gen', ''))
        except ValueError:
            self.write(False)
            return
        SESSION.host.set_teleports(data, pbgen)
        self.write(True)

class PedalboardCvAddressingPluginPortAdd(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        uri = self.get_argument('uri')
        name = self.get_argument('name')
        operational_mode = SESSION.web_cv_addressing_plugin_port_add(uri, name)
        self.write({
            'ok': True,
            'operational_mode': operational_mode,
        })

class PedalboardCvAddressingPluginPortRemove(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        uri = self.get_argument('uri')
        resp = yield gen.Task(SESSION.web_cv_addressing_plugin_port_remove, uri)
        self.write(resp)

class PedalboardTransportSetSyncMode(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self, mode):
        if mode == "/none":
            transport_sync = Profile.TRANSPORT_SOURCE_INTERNAL
        elif mode == "/midi_clock_slave":
            transport_sync = Profile.TRANSPORT_SOURCE_MIDI_SLAVE
        elif mode == "/link":
            transport_sync = Profile.TRANSPORT_SOURCE_ABLETON_LINK
        else:
            logging.error("Invalid sync mode %s", mode)
            self.write(False)
            return
        ok = yield gen.Task(SESSION.web_set_sync_mode, transport_sync)
        self.write(ok)

class SnapshotSave(JsonRequestHandler):
    def post(self):
        ok = SESSION.host.snapshot_save()
        if ok:
            SESSION.host.snapshot_edits_saved()
        SESSION.host.save_snapshots_to_disk()
        self.write(ok)

class SnapshotSaveAs(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        title = self.get_argument('title')
        idx   = SESSION.host.snapshot_saveas(title)
        title = SESSION.host.snapshot_name(idx)
        SESSION.host.snapshot_edits_saved()

        yield gen.Task(SESSION.host.hmi_report_ss_name_if_current, idx)

        # Send WebSocket message to notify clients (e.g., pistomp) of the new snapshot
        SESSION.host.msg_callback("pedal_snapshot %d %s" % (idx, title))
        SESSION.host.save_snapshots_to_disk()
        self.write({
            'ok': idx is not None,
            'id': idx,
            'title': title,
        })

class SnapshotRename(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        idx   = int(self.get_argument('id'))
        title = self.get_argument('title')
        ok    = SESSION.host.snapshot_rename(idx, title)

        if ok:
            title = SESSION.host.snapshot_name(idx)

        yield gen.Task(SESSION.host.hmi_report_ss_name_if_current, idx)

        SESSION.host.save_snapshots_to_disk()
        self.write({
            'ok': ok,
            'title': title,
        })

class SnapshotRemove(JsonRequestHandler):
    def get(self):
        idx = int(self.get_argument('id'))
        ok  = SESSION.host.snapshot_remove(idx)
        SESSION.host.save_snapshots_to_disk()
        self.write(ok)

class SnapshotList(JsonRequestHandler):
    def get(self):
        snapshots = SESSION.host.pedalboard_snapshots
        snapshots = dict((i, snapshots[i]['name']) for i in range(len(snapshots)) if snapshots[i] is not None)
        self.write(snapshots)

class SnapshotName(JsonRequestHandler):
    def get(self):
        arg = self.get_argument('id')
        name = ""
        if arg == "current":
            name = SESSION.host.snapshot_name()
        else:
            idx  = int(arg)
            name = SESSION.host.snapshot_name(idx) or DEFAULT_SNAPSHOT_NAME
        self.write({
            'ok'  : bool(name),
            'name': name
        })

class SnapshotLoad(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        idx = int(self.get_argument('id'))
        abort_catcher = SESSION.host.abort_previous_loading_progress("web SnapshotLoad")
        ok = yield gen.Task(SESSION.host.snapshot_load_gen_helper, idx, False, abort_catcher)
        self.write(ok)

class DashboardClean(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        ok = yield gen.Task(SESSION.reset)
        self.write(ok)

class BankLoad(JsonRequestHandler):
    def get(self):
        # Banks have only bundle and title of each pedalboard, which is the necessary information for the HMI.
        # But for the GUI we need to know information about the used pedalboards

        # First we get all pedalboard info
        allpedals = get_all_pedalboards(kPedalboardInfoBoth)
        pedalboards_data = dict((os.path.abspath(pb['bundle']), pb) for pb in allpedals)

        # List the broken pedalboards, we do not want to show those
        broken_pedalboards = tuple(pb['bundle'] for pb in allpedals if pb['broken'])

        # Get the banks using our broken pedalboards filter
        banks = list_banks(broken_pedalboards)

        # Put the full pedalboard info into banks
        for bank in banks:
            bank_pedalboards = []
            for pb in bank['pedalboards']:
                bundle = os.path.abspath(pb['bundle'])
                try:
                    pbdata = pedalboards_data[bundle]
                except KeyError:
                    continue
                bank_pedalboards.append(pbdata)
            bank['pedalboards'] = bank_pedalboards

        # All set
        self.write(banks)

class BankSave(JsonRequestHandler):
    def post(self):
        banks = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        save_banks(banks)
        self.write(True)

class TemplateHandler(TimelessRequestHandler):
    @gen.coroutine
    def get(self, path):
        # Caching strategy.
        # 1. If we don't have a version parameter, redirect
        curVersion = self.get_version()
        try:
            version = url_escape(self.get_argument('v'))
        except web.MissingArgumentError:
            uri  = self.request.uri
            uri += '&' if self.request.query else '?'
            uri += 'v=%s' % curVersion
            self.redirect(uri)
            return
        # 2. Make sure version is correct
        if IMAGE_VERSION is not None and version != curVersion:
            uri = self.request.uri.replace('v=%s' % version, 'v=%s' % curVersion)
            self.redirect(uri)
            return

        if not path:
            path = 'index.html'
        elif path == 'sdk':
            self.redirect(self.request.full_url().replace("/sdk", ":9000"), True)
            return
        elif path == 'allguis':
            uri = '/allguis.html?v=%s' % curVersion
            self.redirect(uri, True)
            return
        elif path == 'settings':
            uri = '/settings.html?v=%s' % curVersion
            self.redirect(uri, True)
            return
        elif not os.path.exists(os.path.join(HTML_DIR, path)):
            uri = '/?v=%s' % curVersion
            self.redirect(uri)
            return

        loader = Loader(HTML_DIR)
        section = path.split('.',1)[0]

        if section == 'index':
            yield gen.Task(SESSION.wait_for_hardware_if_needed)

        try:
            context = getattr(self, section)()
        except AttributeError:
            context = {}
        self.write(loader.load(path).generate(**context))

    def get_version(self):
        if IMAGE_VERSION is not None and len(IMAGE_VERSION) > 1:
            # strip initial 'v' from version if present
            version = IMAGE_VERSION[1:] if IMAGE_VERSION[0] == "v" else IMAGE_VERSION
            return url_escape('%s-%s' % (version, HTML_FINGERPRINT))
        return str(int(time.time()))

    def get_t3k_api_key(self):
        # precedence: user prefs > system key file next to the MOD api key > build-time env (MOD_TONE3000_CLIENT_ID)
        api_key = SESSION.prefs.get('t3k-api-key', None)

        if not api_key and API_KEY:
            # T3K public system (vendor) api
            file_path = os.path.join(os.path.dirname(API_KEY), 't3k_api_key.pub')
            if os.path.exists(file_path):
                logging.info("T3K reading system wide apikey from: %s", file_path)
                with open(file_path, "r", encoding="utf-8") as f:
                    api_key = f.read().strip()

        if not api_key:
            api_key = TONE3000_CLIENT_ID

        return api_key or ''

    def t3k_available(self, api_key=None):
        # Two independent conditions, and both must hold. The switch (T3K_ENABLED) is the
        # build's decision; the publishable key is what makes the OAuth popup work at all.
        # Without a key the entry points open a splash that only says no key is configured,
        # so they are not offered: the button is removed, not disabled.
        if api_key is None:
            api_key = self.get_t3k_api_key()
        return bool(T3K_ENABLED) and bool(api_key)

    def get_image_version(self):
        # "?v=" without the HTML_FINGERPRINT suffix; pages expose it as VERSION
        version = self.get_argument('v')
        suffix = '-' + HTML_FINGERPRINT
        return version[:-len(suffix)] if version.endswith(suffix) else version

    def index(self):
        user_id = safe_json_load(USER_ID_JSON_FILE, dict)

        with open(DEFAULT_ICON_TEMPLATE, 'r') as fh:
            default_icon_template = mod_squeeze(fh.read())

        with open(DEFAULT_SETTINGS_TEMPLATE, 'r') as fh:
            default_settings_template = mod_squeeze(fh.read())

        pbname = SESSION.host.pedalboard_name
        prname = SESSION.host.snapshot_name()

        fullpbname = pbname or UNTITLED_PEDALBOARD_NAME
        if prname:
            fullpbname += " - " + prname

        hwdesc = get_hardware_descriptor()
        t3k_api_key = self.get_t3k_api_key()

        context = {
            'default_icon_template': default_icon_template,
            'default_settings_template': default_settings_template,
            'default_pedalboard': mod_squeeze(DEFAULT_PEDALBOARD),
            'cloud_url': CLOUD_HTTP_ADDRESS,
            'plugins_url': PLUGINS_HTTP_ADDRESS,
            'pedalboards_url': PEDALBOARDS_HTTP_ADDRESS,
            'controlchain_url': CONTROLCHAIN_HTTP_ADDRESS,
            'hardware_profile': b64encode(json.dumps(SESSION.get_hardware_actuators()).encode("utf-8")),
            'version': self.get_argument('v'),
            'image_version': self.get_image_version(),
            'bin_compat': hwdesc.get('bin-compat', "Unknown"),
            'codec_truebypass': 'true' if hwdesc.get('codec_truebypass', False) else 'false',
            'factory_pedalboards': hwdesc.get('factory_pedalboards', False),
            'platform': hwdesc.get('platform', "Unknown"),
            'addressing_pages': int(hwdesc.get('addressing_pages', 0)),
            'lv2_plugin_dir': mod_squeeze(LV2_PLUGIN_DIR),
            'bundlepath': mod_squeeze(SESSION.host.pedalboard_path),
            'title':  mod_squeeze(pbname),
            'size': json.dumps(SESSION.host.pedalboard_size),
            'fulltitle':  xhtml_escape(fullpbname),
            'titleblend': '' if SESSION.host.pedalboard_name else 'blend',
            'dev_api_class': 'dev_api' if DEV_API else '',
            'using_desktop': 'true' if DESKTOP else 'false',
            # Real bool, for {% if %}. 'using_desktop' above is the *string*
            # 'true'/'false', because it is substituted into JS; both strings
            # are truthy, so it cannot be branched on in the template.
            'desktop_app': DESKTOP,
            'desktop_update_check': 'true' if DESKTOP_UPDATE_CHECK else 'false',
            'desktop_platform': DESKTOP_PLATFORM,
            'using_mod': 'true' if DEVICE_KEY and hwdesc.get('platform', None) is not None else 'false',
            'user_name': mod_squeeze(user_id.get("name", "")),
            'user_email': mod_squeeze(user_id.get("email", "")),
            'favorites': json.dumps(gState.favorites),
            'preferences': json.dumps(SESSION.prefs.prefs),
            'feedback_url': FEEDBACK_URL,
            'bufferSize': get_jack_buffer_size(),
            'sampleRate': get_jack_sample_rate(),
            'patchstorage_enabled': bool(PATCHSTORAGE_ENABLED),
            'patchstorage_api_url': PATCHSTORAGE_API_URL,
            'patchstorage_platform_id': PATCHSTORAGE_PLATFORM_ID,
            'patchstorage_target_id': PATCHSTORAGE_TARGET_ID,
            'patchstorage_pedalboard_platform_id': PATCHSTORAGE_PEDALBOARD_PLATFORM_ID,
            'patchstorage_pedalboard_tag_id': PATCHSTORAGE_PEDALBOARD_TAG_ID,
            # a real bool: index.html branches on it with {% if %}, and the page's own
            # BLOKAS_ENABLED JS global is derived from that branch, not from this value
            'blokas_enabled': bool(BLOKAS_ENABLED),
            't3k_api_key': t3k_api_key,
            't3k_enabled': self.t3k_available(t3k_api_key)
        }
        return context

    def pedalboard(self):
        bundlepath = self.get_argument('bundlepath')

        with open(DEFAULT_ICON_TEMPLATE, 'r') as fh:
            default_icon_template = mod_squeeze(fh.read())

        with open(DEFAULT_SETTINGS_TEMPLATE, 'r') as fh:
            default_settings_template = mod_squeeze(fh.read())

        try:
            pedalboard = get_pedalboard_info(bundlepath)
        except:
            print("ERROR in webserver.py: get_pedalboard_info failed")
            pedalboard = {
                'height': 0,
                'width': 0,
                'title': "",
                'connections': [],
                'plugins': [],
                'hardware': {},
            }

        context = {
            'default_icon_template': default_icon_template,
            'default_settings_template': default_settings_template,
            'pedalboard': b64encode(json.dumps(pedalboard).encode("utf-8"))
        }

        return context

    def allguis(self):
        context = {
            'version': self.get_argument('v'),
            'image_version': self.get_image_version(),
        }
        return context

    def settings(self):
        hwdesc = get_hardware_descriptor()
        prefs = safe_json_load(PREFERENCES_JSON_FILE, dict)

        context = {
            'cloud_url': CLOUD_HTTP_ADDRESS,
            'controlchain_url': CONTROLCHAIN_HTTP_ADDRESS,
            'version': self.get_argument('v'),
            'image_version': self.get_image_version(),
            'hmi_eeprom': 'true' if hwdesc.get('hmi_eeprom', False) else 'false',
            'platform': hwdesc.get('platform', "Unknown"),
            'preferences': json.dumps(prefs),
            'feedback_url': FEEDBACK_URL,
            'bufferSize': get_jack_buffer_size(),
            'bufferSizes': get_allowed_buffer_sizes(),
            'sampleRate': get_jack_sample_rate(),
            'blokas_enabled': bool(BLOKAS_ENABLED)
        }
        return context

    def t3k(self):
        context = {
            'version': self.get_argument('v'),
        }
        return context

    def t3ksplash(self):
        context = {
            'version': self.get_argument('v'),
            't3k_api_key': self.get_t3k_api_key()
        }
        return context

class TemplateLoader(TimelessRequestHandler):
    def get(self, path):
        self.set_header("Content-Type", "text/plain; charset=UTF-8")
        with open(os.path.join(HTML_DIR, 'include', path), 'r') as fh:
            self.write(fh.read())
        self.finish()

class BulkTemplateLoader(TimelessRequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/javascript; charset=UTF-8")
        basedir = os.path.join(HTML_DIR, 'include')
        for template in os.listdir(basedir):
            if not re.match('^[a-z_]+\.html$', template):
                continue
            with open(os.path.join(basedir, template), 'r') as fh:
                contents = fh.read()
            self.write("TEMPLATES['%s'] = '%s';\n\n"
                       % (template[:-5],
                          mod_squeeze(contents)
                          )
                       )
        # MOD Desktop specific templates, exposed as TEMPLATES['desktop_app_<name>'].
        # Skipped entirely on hardware: nothing there renders them, and they are
        # dead weight in a bundle the device parses on every load.
        appdir = os.path.join(basedir, 'desktop-app')
        if DESKTOP and os.path.isdir(appdir):
            for template in os.listdir(appdir):
                if not re.match('^[a-z_]+\.html$', template):
                    continue
                with open(os.path.join(appdir, template), 'r') as fh:
                    contents = fh.read()
                self.write("TEMPLATES['desktop_app_%s'] = '%s';\n\n"
                           % (template[:-5],
                              mod_squeeze(contents)
                              )
                           )
        self.finish()

    # custom call, we cannot use CachedJsonRequestHandler
    def set_default_headers(self):
        TimelessRequestHandler.set_default_headers(self)
        self.set_header("Cache-Control", "public, max-age=31536000")
        self.set_header("Expires", "Mon, 31 Dec 2035 12:00:00 gmt")

class Ping(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def get(self):
        start = end = time.time()

        try:
            online = yield gen.with_timeout(timedelta(seconds=5),
                                            gen.Task(SESSION.web_ping))
        except gen.TimeoutError:
            online = True

        if online:
            end = time.time()
            resp = {
                'ihm_online': online,
                'ihm_time'  : int((end - start) * 1000) or 1,
            }
        else:
            resp = {
                'ihm_online': False,
                'ihm_time'  : 0,
            }

        self.write(resp)

class Hello(RemoteRequestHandler):
    def get(self):
        resp = {
          'online' : len(SESSION.websockets) > 0,
          'version': IMAGE_VERSION,
        }
        self.write(resp)

class TrueBypass(JsonRequestHandler):
    def get(self, channelName, bypassed):
        ok = set_truebypass_value(channelName == "Right", bypassed == "true")
        self.write(ok)

# JACK buffer sizes a unit may run at.
# 64 frames is a Dwarf and Duo X option only: the Duo cannot keep up with it.
JACK_BUFFER_SIZES = (128, 256)
JACK_BUFFER_SIZES_WITH_64 = (64, 128, 256)

def get_allowed_buffer_sizes():
    if get_hardware_descriptor().get('platform', None) in ("dwarf", "duox"):
        return JACK_BUFFER_SIZES_WITH_64
    return JACK_BUFFER_SIZES

def save_jack_buffer_size(size, datadir="/data"):
    """Persist the JACK buffer size for the next boot.
    /data/jack-buffer-size holds the number; /usr/bin/mod-jackd itself only looks for the marker files
    /data/using-256-frames and /data/using-64-frames, so those are kept in sync with it."""
    with open(os.path.join(datadir, "jack-buffer-size"), 'w') as fh:
        fh.write('%d\n' % size)

    for marker, markersize in ((os.path.join(datadir, "using-64-frames"), 64),
                               (os.path.join(datadir, "using-256-frames"), 256)):
        if size == markersize:
            if not os.path.exists(marker):
                with open(marker, 'wb') as fh:
                    fh.write(b"")
        elif os.path.exists(marker):
            os.remove(marker)

    os_sync()

class SetBufferSize(JsonRequestHandler):
    def post(self, size):
        size = int(size)
        oldsize = get_jack_buffer_size()

        if size not in get_allowed_buffer_sizes():
            self.write({
                'ok'  : False,
                'size': oldsize,
            })
            return

        # If running a real MOD, save this setting for next boot
        if IMAGE_VERSION is not None:
            save_jack_buffer_size(size)

        newsize = set_jack_buffer_size(size)
        ok = newsize == size
        self.write({
            'ok'  : ok,
            'size': newsize,
        })

        # The running plugins were instantiated for the old block length and only those with an LV2 options
        # interface are told about the new one by mod-host: reload the pedalboard so every plugin starts afresh.
        if ok and newsize != oldsize:
            def reloaded(ok):
                if not ok:
                    logging.error("[webserver] pedalboard reload after the buffer size change failed")
            IOLoop.instance().add_callback(SESSION.reload_current_pedalboard, reloaded)

class ResetXruns(JsonRequestHandler):
    def post(self):
        reset_xruns()
        self.write(True)

class CpuMonitor(JsonRequestHandler):
    """Turn per-plugin CPU reporting on or off. Values arrive on the websocket as
    "plugin_cpu_load <instance> <percent>", pushed by mod-host, so there is nothing to poll.
    Enabling again resets each plugin's recorded peak."""
    @web.asynchronous
    @gen.engine
    def post(self, enable):
        try:
            ok = yield gen.with_timeout(timedelta(seconds=5),
                                        gen.Task(SESSION.host.monitor_cpu_load, enable == "1"))
        except gen.TimeoutError:
            ok = False
        self.write(bool(ok))

class SwitchCpuFreq(JsonRequestHandler):
    def post(self):
        with open("/sys/devices/system/cpu/cpu0/cpufreq/scaling_available_frequencies", 'r') as fh:
            freqs = fh.read().strip().split(" ")
        with open("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", 'r') as fh:
            cur_freq = fh.read().strip()
        if len(freqs) == 0 or cur_freq not in freqs:
            return self.write(False)
        index = freqs.index(cur_freq) + 1
        if index >= len(freqs):
            index = 0
        next_freq = freqs[index]
        if cur_freq == next_freq:
            return self.write(True)
        with open("/sys/devices/system/cpu/online", 'r') as fh:
            num_start, num_end = tuple(int(i) for i in fh.read().strip().split("-"))
        for num in range(num_start, num_end+1):
            with open("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_setspeed" % num, 'w') as fh:
                fh.write(next_freq)
        self.write(True)

class SetBpm(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        data = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        value = float(data['value'])
        ok = yield gen.Task(SESSION.host.set_transport_bpm, value, True, False, True, False)
        self.write(ok)

class GetBpm(JsonRequestHandler):
    @web.asynchronous
    @gen.engine

    def get(self):
        value = SESSION.host.get_transport_bpm()
        self.write(value)

class SaveSingleConfigValue(JsonRequestHandler):
    def post(self):
        key   = self.get_argument("key")
        value = self.get_argument("value")

        SESSION.prefs.setAndSave(key, value)
        self.write(True)

class SaveUserId(JsonRequestHandler):
    def post(self):
        name  = self.get_argument("name")
        email = self.get_argument("email")
        with TextFileFlusher(USER_ID_JSON_FILE) as fh:
            json.dump({
                "name" : name,
                "email": email,
            }, fh, indent=4)
        self.write(True)

class JackGetMidiDevices(JsonRequestHandler):
    def get(self):
        devsInUse, devList, names, midiAggregatedMode = SESSION.web_get_midi_device_list()
        self.write({
            "devsInUse": devsInUse,
            "devList"  : devList,
            "names"    : names,
            "midiAggregatedMode": midiAggregatedMode
        })

class JackSetMidiDevices(JsonRequestHandler):
    @web.asynchronous
    @gen.engine
    def post(self):
        data = json.loads(self.request.body.decode("utf-8", errors="ignore"))
        devs = data['devs']
        mode = data['midiAggregatedMode']
        loop = data['midiLoopback']
        SESSION.web_set_midi_devices(devs, mode, loop)
        self.write(True)

class FavoritesAdd(JsonRequestHandler):
    def post(self):
        uri = self.get_argument("uri")

        # safety check, no duplicates please
        if uri in gState.favorites:
            print("ERROR: URI '%s' already in favorites" % uri)
            self.write(False)
            return

        # add and save
        gState.favorites.append(uri)
        with TextFileFlusher(FAVORITES_JSON_FILE) as fh:
            json.dump(gState.favorites, fh)

        # done
        self.write(True)

class FavoritesRemove(JsonRequestHandler):
    def post(self):
        uri = self.get_argument("uri")

        # safety check
        if uri not in gState.favorites:
            print("ERROR: URI '%s' not in favorites" % uri)
            self.write(False)
            return

        # remove and save
        gState.favorites.remove(uri)
        with TextFileFlusher(FAVORITES_JSON_FILE) as fh:
            json.dump(gState.favorites, fh)

        # done
        self.write(True)

class AuthNonce(JsonRequestHandler):
    def post(self):
        if token is None:
            message = {}
        else:
            data    = json.loads(self.request.body.decode())
            message = token.create_token_message(data['nonce'])

        self.write(message)

class AuthToken(JsonRequestHandler):
    def post(self):
        access_token = token.decode_and_decrypt(self.request.body.decode())
        # don't ever save this token locally
        self.write({'access_token': access_token})

class RecordingStart(JsonRequestHandler):
    def get(self):
        ok, result = SESSION.web_recording_start()
        if ok:
            self.write({'ok': True, 'filename': result})
        else:
            self.write({'ok': False, 'error': result})

class RecordingStop(JsonRequestHandler):
    def get(self):
        filename, duration = SESSION.web_recording_stop()
        if filename is None:
            self.write({'ok': False, 'error': "not recording"})
        else:
            self.write({'ok': True, 'filename': filename, 'duration': duration})

class RecordingStatus(JsonRequestHandler):
    def get(self):
        recording, filename, elapsed = SESSION.web_recording_status()
        self.write({'recording': recording, 'filename': filename, 'elapsed': elapsed})

class TokensDelete(JsonRequestHandler):
    def get(self):
        tokensConf = os.path.join(DATA_DIR, "tokens.conf")

        if os.path.exists(tokensConf):
            os.remove(tokensConf)
            os_sync()

        self.write(True)

class TokensGet(JsonRequestHandler):
    def get(self):
        tokensConf = os.path.join(DATA_DIR, "tokens.conf")

        if not os.path.exists(tokensConf):
            self.write({ 'ok': False })
            return

        data = safe_json_load(tokensConf, dict)
        keys = data.keys()

        data['ok'] = bool("user_id"       in keys and
                          "access_token"  in keys and
                          "refresh_token" in keys)
        self.write(data)

class TokensSave(JsonRequestHandler):
    @jsoncall
    def post(self):
        tokensConf = os.path.join(DATA_DIR, "tokens.conf")

        data = dict(self.request.body)
        data.pop("expires_in_days")

        with TextFileFlusher(tokensConf) as fh:
            json.dump(data, fh)

        self.write(True)

def _audio_file_size(path):
    # A file can go away between the walk and this call. The panel then shows
    # no size, which is not an error.
    try:
        return os.path.getsize(path)
    except OSError:
        return None

def _audio_file_entries(files):
    return [
        {'fullname': f, 'basename': os.path.basename(f), 'size': _audio_file_size(f)}
        for f in files
    ]

class SfzBuilderBanks(JsonRequestHandler):
    def get(self):
        banks = sfz_list_banks()
        # The bank list shows how many samples each bank holds. The count comes
        # from the same walk that the sample list uses.
        counts = {}
        for name in banks:
            try:
                counts[name] = len(list_bank_samples(name))
            except (ValueError, OSError):
                pass
        self.write({'ok': True, 'banks': banks, 'counts': counts})

class SfzBuilderBank(JsonRequestHandler):
    def get(self):
        try:
            state = load_bank(self.get_argument('name', ''))
        except ValueError as e:
            self.write({'ok': False, 'error': str(e)})
            return
        state['ok'] = True
        self.write(state)

    @jsoncall
    def post(self):
        try:
            path = create_bank(self.request.body.get('name'))
        except ValueError as e:
            self.write({'ok': False, 'error': str(e)})
            return
        self.write({'ok': True, 'name': os.path.basename(path)})

class SfzBuilderBankRename(JsonRequestHandler):
    @jsoncall
    def post(self):
        body = self.request.body
        try:
            name = rename_bank(body.get('name'), body.get('new_name'))
        except (ValueError, OSError) as e:
            self.write({'ok': False, 'error': str(e)})
            return
        self.write({'ok': True, 'name': name})

class SfzBuilderBankDelete(JsonRequestHandler):
    @jsoncall
    def post(self):
        try:
            name = delete_bank(self.request.body.get('name'))
        except (ValueError, OSError) as e:
            self.write({'ok': False, 'error': str(e)})
            return
        self.write({'ok': True, 'name': name})

class SfzBuilderSamples(JsonRequestHandler):
    def get(self):
        try:
            files = list_bank_samples(self.get_argument('bank', ''))
        except ValueError as e:
            self.write({'ok': False, 'error': str(e)})
            return
        self.write({'ok': True, 'files': _audio_file_entries(files)})

class SfzBuilderDevice(JsonRequestHandler):
    def get(self):
        try:
            files = list_device_samples(self.get_argument('exclude_bank', None))
        except ValueError as e:
            self.write({'ok': False, 'error': str(e)})
            return
        self.write({'ok': True, 'files': _audio_file_entries(files)})

class SfzBuilderUsb(JsonRequestHandler):
    def get(self):
        self.write({'ok': True, 'files': _audio_file_entries(list_usb_samples())})

# The most one upload may carry, for each file and for the batch together.
#
# The number is under Tornado's own max_buffer_size, which is 100 MB and which
# this application does not change. That limit is the real ceiling: Tornado
# holds the whole request body in memory and drops the connection when the body
# goes past it, which reaches the panel as a failed request and no reason. The
# cap below is hit first, so the panel can say what happened instead.
MAX_UPLOAD_BYTES = 64 * 1024 * 1024

class SfzBuilderUpload(JsonRequestHandler):
    def post(self):
        try:
            path = create_bank(self.get_argument('bank', ''))
        except ValueError as e:
            self.write({'ok': False, 'error': str(e)})
            return

        # Every file is checked before any file is written. The first version
        # wrote as it went and returned on the first name that was not audio,
        # which left the files before it in the bank and told the panel the
        # upload had failed. A batch now lands whole or not at all.
        entries = []
        total = 0
        for upload in self.request.files.values():
            for entry in upload:
                filename = sanitize_filename(entry['filename'])
                if not filename.lower().endswith(AUDIO_EXTENSIONS):
                    self.write({'ok': False, 'error': 'not an audio file: %s' % entry['filename']})
                    return
                if len(entry['body']) > MAX_UPLOAD_BYTES:
                    self.write({'ok': False, 'error': '%s is larger than %d MB'
                                % (entry['filename'], MAX_UPLOAD_BYTES // (1024 * 1024))})
                    return
                total += len(entry['body'])
                if total > MAX_UPLOAD_BYTES:
                    self.write({'ok': False, 'error': 'that upload is larger than %d MB'
                                % (MAX_UPLOAD_BYTES // (1024 * 1024))})
                    return
                entries.append((filename, entry['body']))

        used = set(os.listdir(path))
        saved = []
        for filename, body in entries:
            filename = unique_filename(filename, used)
            with open(os.path.join(path, filename), 'wb') as fh:
                fh.write(body)
            used.add(filename)
            saved.append(filename)

        self.write({'ok': True, 'files': saved})

class SfzBuilderBuild(JsonRequestHandler):
    @jsoncall
    def post(self):
        body = self.request.body
        try:
            result = build_bank(body.get('name'), body.get('base_note', 36), body.get('slots', []))
        except ValueError as e:
            self.write({'ok': False, 'error': str(e)})
            return
        self.write(result)

class SfzBuilderAudio(web.StaticFileHandler):
    def initialize(self):
        web.StaticFileHandler.initialize(self, path='/')

    @classmethod
    def get_absolute_path(cls, root, path):
        return path

    # Tornado calls this with (root, absolute_path). The root is unused here,
    # because get_absolute_path() above passes the full path straight through.
    def validate_absolute_path(self, root, absolute_path):
        absolute_path = os.path.realpath(absolute_path)

        allowed = (os.path.realpath(USER_FILES_DIR), os.path.realpath('/media'))
        if not any(absolute_path.startswith(base + os.sep) for base in allowed):
            raise web.HTTPError(403, 'Access denied')

        # This endpoint previews samples. It must not serve any other file.
        if not absolute_path.lower().endswith(AUDIO_EXTENSIONS):
            raise web.HTTPError(403, 'Not an audio file')

        if not os.path.isfile(absolute_path):
            raise web.HTTPError(404)

        return absolute_path

class FilesUpload(SimpleFileReceiver):
    """
    This is used by the web interface to upload a user file

    Returns the path to the saved file
    """
    base_path = basepath = os.path.join(USER_FILES_DIR)
    filetypes = {
        ".nam": "nammodel",
        ".wav": "cabsim",
        ".aidax": "aidadspmodel"
    }

    @staticmethod
    def sanitize_filename(filename: str, replacement: str = "-") -> str:
        # 1. Normalize Unicode (e.g., convert accented characters like 'é' -> 'e')
        filename = unicodedata.normalize('NFKD', filename).encode('ascii', 'ignore').decode('ascii')

        # 2. Remove characters that are unsafe across OS (Windows, Linux, macOS)
        # Allows only alphanumeric, hyphens, underscores, and dots
        filename = re.sub(r'[^a-zA-Z0-9._\- !\+\(\)\[\]\{\}\.\,\;\:\"\']', replacement, filename)

        # 3. Collapse multiple consecutive replacement characters into one
        filename = re.sub(re.escape(replacement) + '+', replacement, filename)

        # 4. Strip leading/trailing whitespaces, dots, and replacement characters
        filename = filename.strip(' .' + replacement)

        # 5. Fallback for empty strings
        return filename or "unnamed_file"

    @property
    def destination_dir(self):
        return '/tmp'

    @web.asynchronous
    @gen.engine
    def process_file(self, basename, headers, callback=lambda:None):
        # `headers` is passed by SimpleFileReceiver.post. The upload call is
        # gen.Task(process_file, basename, headers), so omitting it makes the
        # request fail with 500 before any file is written.
        source_file = os.path.join(self.destination_dir, basename)
        config = json.loads(urllib.parse.unquote(self.request.headers.get("X-Upload-Config", "{}")))

        logging.info("FilesUpload %s destination filename ''%s''", source_file, config.get('filename', '') if config else 'no config available')
        if not os.path.exists(source_file):
            callback()
            return

        if not os.path.exists(self.destination_dir):
            os.mkdir(self.destination_dir)

        # directory: subfolder where save the file,
        # onDirectoryConflict: what to do if directory already exists: 'rename' or merge
        # filename: filename
        # metadata:
        #     are saved in the same folder with the same name of the filename and the extension from the source (eg. t3k)
        #     the metadata file content is the values inside the data tag JSON format
        #     {
        #       source: 'T3K',
        #       data: {
        #           toneId: tone.id,
        #           modelId: model.id
        #       }
        #
        filetypes = {
            ".nam": "nammodel",
            ".wav": "cabsim",
            ".aidax": "aidadspmodel"
        }
        model_file_name = FilesUpload.sanitize_filename(config.get('filename', basename))
        model_base_name, ext = os.path.splitext(model_file_name)
        filetype = config.get('filetype', None)

        if filetype is None:
            # try from the extension
            filetype = filetypes.get(ext, 'ir')

        directory, _ = FilesList._get_dir_and_extensions_for_filetype(filetype)
        if directory is None:
            logging.error("no directory found for filetype: %s, extension: %s", filetype, ext)
            os.remove(source_file)
            callback()
            return
        configDirectory = config.get('directory', "")
        if configDirectory:
            model_dir_name = FilesUpload.sanitize_filename(configDirectory)
        else:
            model_dir_name = ""
        basepath = os.path.join(USER_FILES_DIR, directory) # eg. /user-files/NAM Models/
        dirname = os.path.join(basepath, model_dir_name) # eg. /user-files/NAM Models/VOX AC 30/
        onDirectoryConflict = config.get('onDirectoryConflict', 'merge').lower()
        # logging.debug("model_file_name %s, model_base_name %s, ext %s, directory %s, model_dir_name %s, basepath %s, dirname %s",
        #               model_file_name, model_base_name, ext, directory, model_dir_name, basepath, dirname)
        if model_dir_name != "" and onDirectoryConflict == 'rename':
            index = 0
            while os.path.exists(dirname):
                index += 1
                model_dir_name = FilesUpload.sanitize_filename(configDirectory) + " {:02d}".format(index)
                dirname = os.path.join(basepath, model_dir_name)

        model_name = FilesUpload.sanitize_filename(model_base_name)
        fullname = os.path.join(dirname, model_file_name) # eg. /user-files/NAM Models/T3K/VOX AC 30/VOX AC 30 Clean.nam
        index = 0
        while os.path.exists(fullname):
            index += 1
            model_name = FilesUpload.sanitize_filename(model_base_name) + " {:02d}".format(index)
            model_file_name = model_name + ext
            fullname = os.path.join(dirname, model_file_name) # eg. /user-files/NAM Models/T3K/VOX AC 30/VOX AC 30 Clean.nam

        try:
            os.makedirs(dirname, exist_ok=True)
            shutil.move(source_file, fullname)
        except OSError as exc:
            logging.exception("FilesUpload could not save %s", fullname)
            self.result = {'error': 'could not save %s: %s' % (fullname, exc)}
            callback()
            return

        self.result = {
            'fullname': fullname,
            'dirname': model_dir_name,
            'basename': model_file_name,
            'basepath': basepath,
            'filetype': filetype,
        }
        callback()

class FilesList(JsonRequestHandler):
    complete_audiofile_exts = AUDIO_EXTENSIONS

    hq_audiofile_exts = (
        ".aif", ".aifc", ".aiff", ".flac", ".w64", ".wav",
    )

    @classmethod
    def _get_dir_and_extensions_for_filetype(kls, filetype):
        if filetype == "audioloop":
            return ("Audio Loops", kls.complete_audiofile_exts)

        elif filetype == "audiorecording":
            return ("Audio Recordings", kls.complete_audiofile_exts)

        elif filetype == "audiosample":
            return ("Audio Samples", kls.complete_audiofile_exts)

        elif filetype == "audiotrack":
            return ("Audio Tracks", kls.complete_audiofile_exts)

        elif filetype == "cabsim":
            return ("Speaker Cabinets IRs", kls.hq_audiofile_exts)

        elif filetype == "h2drumkit":
            return ("Hydrogen Drumkits", (".h2drumkit",))

        elif filetype == "ir":
            return ("Reverb IRs", kls.hq_audiofile_exts)

        elif filetype == "midiclip":
            return ("MIDI Clips", (".mid", ".midi"))

        elif filetype == "midisong":
            return ("MIDI Songs", (".mid", ".midi"))

        elif filetype == "sf2":
            return ("SF2 Instruments", (".sf2", ".sf3"))

        elif filetype == "sfz":
            return ("SFZ Instruments", (".sfz",))
        
        elif filetype == "tapf":
            return ("Amplifier Profiles", (".tapf",))

        elif filetype == "aidadspmodel":
            return ("Aida DSP Models", (".aidax",".json",))

        elif filetype == "nammodel":
            return ("NAM Models", (".nam",))

        elif filetype == "easyspinprog":
            return ("Easy Spin Programs", (".json",))

        else:
            return (None, ())

    def prepare(self):
        filetypes = self.get_argument('types', None)
        if filetypes is None:
            raise web.HTTPError(501, "Missing types")

        self.filetypes = filetypes.split(",")

    def get(self):
        retfiles = {}
        fullnames = []

        for filetype in self.filetypes:
            datadir, extensions = self._get_dir_and_extensions_for_filetype(filetype)

            if datadir is None:
                continue

            basepath = os.path.join(USER_FILES_DIR, datadir)
            for root, dirs, files in os.walk(basepath):
                for name in tuple(name for name in sorted(files) if name.lower().endswith(extensions)):
                    fullname = os.path.join(root, name)
                    fullnames.append(fullname)
                    retfiles[fullname] = {
                        'fullname': fullname,
                        'dirname': root[len(basepath) + 1:],
                        'basename': name,
                        'basepath': basepath,
                        'filetype': filetype,
                    }

        fullnames.sort()

        self.write({
            'ok': True,
            'files': tuple(retfiles[fn] for fn in fullnames),
        })

settings = {'log_function': lambda handler: None} if not LOG else {}

application = web.Application(
        EffectInstaller.urls('effect/install') +
        PedalboardInstaller.urls('pedalboard/install') +
        [
            (r"/patchstorage/auth", PatchstorageAuth),
            (r"/patchstorage/login", PatchstorageLogin),
            (r"/patchstorage/logout", PatchstorageLogout),
            (r"/patchstorage/share/info", PatchstorageShareInfo),
            (r"/patchstorage/share", PatchstorageShare),

            (r"/system/info", SystemInfo),
            (r"/system/prefs", SystemPreferences),
            (r"/system/exechange", SystemExeChange),
            (r"/system/cleanup", SystemCleanup),

            (r"/update/download/", UpdateDownload),
            (r"/update/begin", UpdateBegin),

            (r"/controlchain/download/", ControlChainDownload),
            (r"/controlchain/cancel/", ControlChainCancel),

            (r"/resources/(.*)", EffectResource),

            # plugin management
            (r"/effect/add/*(/[A-Za-z0-9_/]+[^/])/?", EffectAdd),
            (r"/effect/remove/*(/[A-Za-z0-9_/]+[^/])/?", EffectRemove),
            (r"/effect/get", EffectGet),
            (r"/effect/get_non_cached", EffectGetNonCached),
            (r"/effect/bulk/?", EffectBulk),
            (r"/effect/list", EffectList),

            # plugin parameters
            (r"/effect/parameter/address/*(/[A-Za-z0-9_:/]+[^/])/?", EffectParameterAddress),
            (r"/effect/parameter/set/?", EffectParameterSet),
            (r"/effect/parameter/pi_stomp_set/*(/[A-Za-z0-9_:/]+[^/])/?", EffectParameterSetPiStomp),
            (r"/effect/parameter/pi_stomp_get/*(/[A-Za-z0-9_:/]+[^/])/?", EffectParameterGetPiStomp),

            # plugin presets
            (r"/effect/preset/load/*(/[A-Za-z0-9_/]+[^/])/?", EffectPresetLoad),
            (r"/effect/preset/save_new/*(/[A-Za-z0-9_/]+[^/])/?", EffectPresetSaveNew),
            (r"/effect/preset/save_replace/*(/[A-Za-z0-9_/]+[^/])/?", EffectPresetSaveReplace),
            (r"/effect/preset/delete/*(/[A-Za-z0-9_/]+[^/])/?", EffectPresetDelete),
            (r"/effect/preset/export/*(/[A-Za-z0-9_/]+[^/])/?", EffectPresetExport),
            (r"/effect/preset/import/*(/[A-Za-z0-9_/]+[^/])/?", EffectPresetImport),

            # plugin resources
            (r"/effect/image/(screenshot|thumbnail).png", EffectImage),
            (r"/effect/file/(.*)", EffectFile),

            # connections
            (r"/effect/connect/*(/[A-Za-z0-9_/]+[^/]),([A-Za-z0-9_/]+[^/])/?", EffectConnect),
            (r"/effect/disconnect/*(/[A-Za-z0-9_/]+[^/]),([A-Za-z0-9_/]+[^/])/?", EffectDisconnect),

            (r"/effect/t3k/select/*(/[A-Za-z0-9_/]+[^/])/?", EffectT3KSelect),

            (r"/package/uninstall", PackageUninstall),

            # pedalboard stuff
            (r"/pedalboard/list", PedalboardList),
            (r"/pedalboard/current", PedalboardCurrent),
            (r"/pedalboard/save", PedalboardSave),
            (r"/pedalboard/teleports/?", PedalboardTeleports),
            (r"/pedalboard/pack_bundle/?", PedalboardPackBundle),
            (r"/pedalboard/load_bundle/", PedalboardLoadBundle),
            (r"/pedalboard/load_remote/*(/[A-Za-z0-9_/]+[^/])/?", PedalboardLoadRemote),
            (r"/pedalboard/load_web/", PedalboardLoadWeb),
            (r"/pedalboard/file/export/?", PedalboardFileExport),
            (r"/pedalboard/file/import/?", PedalboardFileImport),
            (r"/pedalboard/file/load/?", PedalboardFileLoad),
            (r"/pedalboard/factorycopy/", PedalboardFactoryCopy),
            (r"/pedalboard/info/", PedalboardInfo),
            (r"/pedalboard/remove/", PedalboardRemove),
            (r"/pedalboard/image/(screenshot|thumbnail).png", PedalboardImage),
            (r"/pedalboard/image/generate", PedalboardImageGenerate),
            (r"/pedalboard/image/check", PedalboardImageCheck),
            (r"/pedalboard/image/wait", PedalboardImageWait),
            (r"/pedalboard/cv_addressing_plugin_port/add", PedalboardCvAddressingPluginPortAdd),
            (r"/pedalboard/cv_addressing_plugin_port/remove", PedalboardCvAddressingPluginPortRemove),
            (r"/pedalboard/transport/set_sync_mode/*(/[A-Za-z0-9_:/]+[^/])/?", PedalboardTransportSetSyncMode),

            # Pedalboard Snapshot handling
            (r"/controls/?", ControlsModel),
            (r"/controls/save/?", ControlsSave),
            (r"/controls/summary/?", ControlsSummary),

            (r"/snapshot/save", SnapshotSave),
            (r"/snapshot/saveas", SnapshotSaveAs),
            (r"/snapshot/rename", SnapshotRename),
            (r"/snapshot/remove", SnapshotRemove),
            (r"/snapshot/list", SnapshotList),
            (r"/snapshot/name", SnapshotName),
            (r"/snapshot/load", SnapshotLoad),

            # bank stuff
            (r"/banks/?", BankLoad),
            (r"/banks/save/?", BankSave),

            (r"/auth/nonce/?$", AuthNonce),
            (r"/auth/token/?$", AuthToken),

            (r"/recording/start", RecordingStart),
            (r"/recording/stop", RecordingStop),
            (r"/recording/status", RecordingStatus),
            (r"/recording/file/(.*)", web.StaticFileHandler, {"path": RECORDINGS_DIR}),

            (r"/tokens/delete", TokensDelete),
            (r"/tokens/get", TokensGet),
            (r"/tokens/save/?", TokensSave),

            # file listing etc
            (r"/files/list/?", FilesList),
            (r"/files/upload/?", FilesUpload),

            # sfz sound-bank builder
            (r"/sfzbuilder/banks/?", SfzBuilderBanks),
            (r"/sfzbuilder/bank/?", SfzBuilderBank),
            (r"/sfzbuilder/bank/rename/?", SfzBuilderBankRename),
            (r"/sfzbuilder/bank/delete/?", SfzBuilderBankDelete),
            (r"/sfzbuilder/samples/?", SfzBuilderSamples),
            (r"/sfzbuilder/device/?", SfzBuilderDevice),
            (r"/sfzbuilder/usb/?", SfzBuilderUsb),
            (r"/sfzbuilder/upload/?", SfzBuilderUpload),
            (r"/sfzbuilder/audio/(.*)", SfzBuilderAudio),
            (r"/sfzbuilder/build/?", SfzBuilderBuild),

            (r"/reset/?", DashboardClean),

            (r"/sdk/install/?", SDKEffectInstaller),
            (r"/sdk/update", SDKEffectUpdater),

            (r"/jack/get_midi_devices", JackGetMidiDevices),
            (r"/jack/set_midi_devices", JackSetMidiDevices),

            (r"/favorites/add", FavoritesAdd),
            (r"/favorites/remove", FavoritesRemove),

            (r"/config/set", SaveSingleConfigValue),

            (r"/ping/?", Ping),
            (r"/hello/?", Hello),

            (r"/truebypass/(Left|Right)/(true|false)", TrueBypass),
            (r"/set_buffersize/(64|128|256)", SetBufferSize),
            (r"/reset_xruns/", ResetXruns),
            (r"/switch_cpu_freq/", SwitchCpuFreq),
            (r"/set_bpm", SetBpm),
            (r"/get_bpm", GetBpm),
            (r"/cpu_monitor/(0|1)", CpuMonitor),

            (r"/save_user_id/", SaveUserId),

            (r"/(index.html)?$", TemplateHandler),
            (r"/([a-z0-9]+\.html)$", TemplateHandler),
            (r"/(allguis|sdk|settings)$", TemplateHandler),
            (r"/load_template/([a-z_]+\.html)$", TemplateLoader),
            # These routes must come before the catch-all below. The islands
            # and the Tone3000 client load their own files with import() and
            # no "?v=" query, so they need a cache policy that revalidates.
            # See IslandStaticFileHandler.
            (r"/js/app/(.*)", IslandStaticFileHandler, {"path": os.path.join(HTML_DIR, "js", "app")}),
            (r"/js/lib/t3k/(.*)", IslandStaticFileHandler, {"path": os.path.join(HTML_DIR, "js", "lib", "t3k")}),
            (r"/js/templates.js$", BulkTemplateLoader),

            (r"/websocket/?$", ServerWebSocket),
            (r"/rpbsocket/?$", RemotePedalboardWebSocket),
            (r"/rplsocket/?$", RemotePluginWebSocket),

            (r"/(.*)", TimelessStaticFileHandler, {"path": HTML_DIR}),
        ],
        debug = bool(LOG >= 2), **settings)

def signal_hmi_screenshot():
    with open("/root/hmi-screenshot-mode", 'r') as fh:
        screen = int(fh.read().strip())
    os.remove("/root/hmi-screenshot-mode")
    SESSION.hmi.screenshot(screen)

def signal_device_firmware_updated():
    os.remove(UPDATE_CC_FIRMWARE_FILE)
    SESSION.signal_device_updated()

def signal_boot_check():
    with open("/root/boot-system-check", 'r') as fh:
        countRead = fh.read().strip()
        countNumb = int(countRead) if countRead else 0

    with TextFileFlusher("/root/boot-system-check") as fh:
        fh.write("%i\n" % (countNumb+1))

    run_command(["hmi-reset"], None, signal_boot_check_step2)

def signal_boot_check_step2(r):
    os_sync()
    run_command(["reboot"], None, None)

def signal_upgrade_check():
    with open("/root/check-upgrade-system", 'r') as fh:
        countRead = fh.read().strip()
        countNumb = int(countRead) if countRead else 0

    with TextFileFlusher("/root/check-upgrade-system") as fh:
        fh.write("%i\n" % (countNumb+1))

    SESSION.hmi.restore()

def signal_recv(sig, _=0):
    if sig == SIGUSR1:
        if os.path.exists("/root/hmi-screenshot-mode"):
            func = signal_hmi_screenshot
        elif os.path.exists(UPDATE_CC_FIRMWARE_FILE):
            func = signal_device_firmware_updated
        else:
            func = SESSION.signal_save
    elif sig == SIGUSR2:
        if os.path.exists("/root/boot-system-check") and \
           os.path.exists("/etc/systemd/system/boot-system-check.service"):
            func = signal_boot_check
        elif os.path.exists("/root/check-upgrade-system") and \
           os.path.exists("/etc/systemd/system/upgrade-system-check.service"):
            func = signal_upgrade_check
        else:
            func = SESSION.signal_disconnect
    else:
        return

    IOLoop.instance().add_callback_from_signal(func)

def prepare(isModApp = False):
    check_environment()
    lv2_init()

    gState.favorites = safe_json_load(FAVORITES_JSON_FILE, list)

    if len(gState.favorites) > 0:
        uris = get_plugin_list()
        for uri in gState.favorites:
            if uri not in uris:
                gState.favorites.remove(uri)

    if False:
        print("Scanning plugins, this may take a little...")
        get_all_plugins()
        print("Done!")

    if haveSignal and not isModApp:
        signal(SIGUSR1, signal_recv)
        signal(SIGUSR2, signal_recv)
        set_process_name("mod-ui")

    application.listen(DEVICE_WEBSERVER_PORT, address=("127.0.0.1" if DESKTOP else "0.0.0.0"))

    def checkhost():
        if SESSION.host.readsock is None or SESSION.host.writesock is None:

            if SESSION.host.readsock is None:
                print("Readsock none")

            if SESSION.host.writesock is None:
                print("Writesock none")

            print("Host failed to initialize, is the backend running?")
            SESSION.host.close_jack()
            if not isModApp:
                sys.exit(1)

        elif not SESSION.host.connected:
            ioinstance.call_later(0.2, checkhost)

    ioinstance = IOLoop.instance()
    ioinstance.add_callback(checkhost)

def start():
    IOLoop.instance().start()

def stop():
    IOLoop.instance().stop()

def run():
    prepare()
    start()

if __name__ == "__main__":
    run()
