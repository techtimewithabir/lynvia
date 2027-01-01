"""Windows default playback/recording device protection (v1.0.3).

Real-device failure this fixes: installing VB-CABLE (or any virtual cable)
can make "CABLE Input" the Windows default PLAYBACK device. From then on
every app's sound goes into the cable instead of the speakers/headset —
the user hears nothing ("sound ashena") and Lynvia's WASAPI loopback
captures the cable (silence / the phone's own mic) instead of PC sound.

Policy (corrected in v1.0.3 after a real-PC false alarm):
- A virtual cable as default PLAYBACK is a hijack: warn loudly, offer a
  one-click fix that restores a real playback device (the snapshotted
  original when known, else the best active real endpoint).
- A virtual cable as default RECORDING is NOT a problem and must never
  banner or be "fixed" in-app: the user may deliberately want apps to
  hear the phone mic by default (e.g. "Virtual Mic for AudioRelay" /
  "CABLE Output"), and it has no effect on PC sound coming out of the
  speakers. v1.0.2 warned about it and falsely claimed PC sound was
  being lost while everything actually worked.
- The installer / in-app driver setup still snapshots the user's
  default playback + recording endpoints BEFORE running VB-Audio's
  setup and restores BOTH afterwards (DefaultDeviceGuard.restore), so
  the driver install itself never changes either default. Only the
  in-app banner/fix path is playback-only.

Mechanism: the documented-in-practice IPolicyConfig COM interface via
ctypes (the same interface the Windows Sound control panel uses;
SetDefaultEndpoint for eConsole/eMultimedia/eCommunications), with
IMMDeviceEnumerator to read the current defaults. Endpoint names/IDs
come from the MMDevices registry (see lynvia_vmic.registry_endpoints).
There is no supported registry write for the WASAPI default, so if COM
fails we log it and tell the user the manual steps — never fake success.

The planning logic (choose_real_endpoint / plan_restore) is pure and
unit-tested off Windows; only the COM calls are Windows-only.
"""
import json, os, time

from lynvia_vmic import is_virtual_endpoint_name, registry_endpoints

FLOWS = ("render", "capture")
FLOW_LABEL = {"render": "playback", "capture": "recording"}


def _name(ep):
    return (ep or {}).get("name", "") if isinstance(ep, dict) else str(ep or "")


def _id(ep):
    return (ep or {}).get("id", "") if isinstance(ep, dict) else ""


def is_virtual_default(ep):
    """True when this default endpoint is a virtual cable. Only a
    problem for PLAYBACK (see module policy); a virtual recording
    default is the user's own choice."""
    return bool(ep) and is_virtual_endpoint_name(_name(ep))


def _real_score(ep):
    """Preference among real endpoints when the original is unknown:
    speakers/headphones/headset first, microphones never for playback."""
    low = _name(ep).lower()
    score = 50
    for i, hint in enumerate(("speakers", "headphones", "headset",
                              "earbuds", "realtek", "bluetooth")):
        if hint in low:
            score = min(score, i * 5)
    if "microphone" in low or low.startswith("mic"):
        score += 40
    if "digital" in low or "hdmi" in low or "display" in low:
        score += 10   # monitor/HDMI audio is real but rarely the intent
    return score


def choose_real_endpoint(endpoints, saved_id=""):
    """Best active NON-virtual endpoint: the saved original when it is
    still present and real, else the highest-preference real endpoint,
    else None. Virtual cables are never chosen."""
    eps = [e for e in (endpoints or []) if e and not is_virtual_endpoint_name(_name(e))]
    if saved_id:
        for e in eps:
            if _id(e) == saved_id:
                return e
    if not eps:
        return None
    return sorted(eps, key=_real_score)[0]


def plan_restore(before, after, endpoints_by_flow):
    """Pure decision: which defaults must be (re)set after a driver
    install / fix. before/after: {"render": ep|None, "capture": ep|None}
    snapshots; endpoints_by_flow: {"render": [ep...], "capture": [ep...]}.
    Returns [(flow, endpoint, reason), ...].

    Rules: a virtual cable as default is always replaced (by the
    pre-install original when that was real and still exists, else the
    best real endpoint). A default that the installer changed away from
    the user's real original is restored to that original. An unchanged
    real default is left alone."""
    actions = []
    for flow in FLOWS:
        cur = (after or {}).get(flow)
        orig = (before or {}).get(flow)
        eps = (endpoints_by_flow or {}).get(flow) or []
        if is_virtual_default(cur):
            target = choose_real_endpoint(
                eps, saved_id=_id(orig) if orig and not is_virtual_default(orig) else "")
            if target is not None:
                actions.append((flow, target,
                                "default %s was virtual cable %r"
                                % (FLOW_LABEL[flow], _name(cur))))
            continue
        if orig and cur and _id(orig) and _id(cur) != _id(orig) \
                and not is_virtual_default(orig):
            target = choose_real_endpoint(eps, saved_id=_id(orig))
            if target is not None and _id(target) == _id(orig):
                actions.append((flow, target,
                                "driver install changed default %s from %r to %r"
                                % (FLOW_LABEL[flow], _name(orig), _name(cur))))
    return actions


def plan_fix_playback(before, after, endpoints_by_flow):
    """Pure decision for the in-app "Fix default device" button and the
    already-installed upgrade path (v1.0.3): PLAYBACK ONLY.

    Returns [(flow, endpoint, reason), ...] with at most one action,
    for flow "render", and only when the current default playback
    device is a virtual cable (the hijack that swallows PC sound).
    The recording default is NEVER touched here — a virtual recording
    default (CABLE Output / Virtual Mic for AudioRelay) is a legitimate
    user choice. Driver-install-time preservation of both defaults is
    plan_restore's job, not this one's."""
    cur = (after or {}).get("render")
    if not is_virtual_default(cur):
        return []
    orig = (before or {}).get("render")
    eps = (endpoints_by_flow or {}).get("render") or []
    target = choose_real_endpoint(
        eps, saved_id=_id(orig) if orig and not is_virtual_default(orig) else "")
    if target is None:
        return []
    return [("render", target,
             "default playback was virtual cable %r" % _name(cur))]


def snapshot_path(data_dir):
    return os.path.join(data_dir, "default_devices.json")


def save_snapshot(path, snap, log=lambda m: None):
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "defaults": snap}, f, indent=1)
    except OSError as e:
        log("could not save default-device snapshot: %s" % e)


def load_snapshot(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        snap = data.get("defaults") or {}
        return {flow: snap.get(flow) for flow in FLOWS}
    except (OSError, ValueError, AttributeError):
        return None


# ---------------- COM (Windows only) ----------------
# IMMDeviceEnumerator / IPolicyConfig GUIDs and vtable layouts are the
# long-stable ones used by the Sound control panel and every audio tool.
_CLSID_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C47663630D2E}"
_IID_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_CLSID_POLICY = "{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"
_IID_POLICY = "{F8679F50-850A-41CF-9C72-430F290290C8}"
# IMMDeviceEnumerator vtable: 0 QI, 1 AddRef, 2 Release,
# 3 EnumAudioEndpoints, 4 GetDefaultAudioEndpoint, 5 GetDevice, ...
# IMMDevice vtable: 0 QI, 1 AddRef, 2 Release, 3 Activate,
# 4 OpenPropertyStore, 5 GetId, 6 GetState.
# IPolicyConfig vtable: 0 QI, 1 AddRef, 2 Release, 3 GetMixFormat,
# 4 GetDeviceFormat, 5 ResetDeviceFormat, 6 SetDeviceFormat,
# 7 GetProcessingPeriod, 8 SetProcessingPeriod, 9 GetShareMode,
# 10 SetShareMode, 11 GetPropertyValue, 12 SetPropertyValue,
# 13 SetDefaultEndpoint, 14 SetEndpointVisibility.
_VT_GET_DEFAULT = 4
_VT_GET_ID = 5
_VT_SET_DEFAULT = 13
_VT_RELEASE = 2
_E_RENDER, _E_CAPTURE = 0, 1
_ROLES = (0, 1, 2)          # eConsole, eMultimedia, eCommunications
_CLSCTX_ALL = 0x17


class _GUID(object):
    pass


def _guid(text):
    import ctypes
    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8)]
    g = GUID()
    ctypes.windll.ole32.CLSIDFromString(text, ctypes.byref(g))
    return g


def _com_call(ptr, index, restype, argtypes, *args):
    """Call vtable[index] on a COM interface pointer (ctypes, 32/64-bit)."""
    import ctypes
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents
    fn_addr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)(ptr, *args)


def _release(ptr):
    if ptr:
        try:
            _com_call(ptr, _VT_RELEASE, _ulong(), [])
        except Exception:
            pass


def _ulong():
    import ctypes
    return ctypes.c_ulong


def _co_create(clsid, iid):
    import ctypes
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0x2)   # COINIT_APARTMENTTHREADED; S_FALSE ok
    out = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(_guid(clsid)), None,
                                _CLSCTX_ALL, ctypes.byref(_guid(iid)),
                                ctypes.byref(out))
    if hr != 0 or not out.value:
        raise OSError("CoCreateInstance %s failed hr=0x%08x"
                      % (clsid, hr & 0xFFFFFFFF))
    return out


def com_get_default_endpoint_id(flow):
    """Endpoint ID string of the current default, or None off Windows /
    on failure. Caller logs; this never raises."""
    if os.name != "nt":
        return None
    import ctypes
    enum = dev = None
    try:
        enum = _co_create(_CLSID_ENUMERATOR, _IID_ENUMERATOR)
        dev = ctypes.c_void_p()
        hr = _com_call(enum, _VT_GET_DEFAULT, ctypes.c_long,
                       [ctypes.c_int, ctypes.c_int,
                        ctypes.POINTER(ctypes.c_void_p)],
                       _E_RENDER if flow == "render" else _E_CAPTURE, 0,
                       ctypes.byref(dev))
        if hr != 0 or not dev.value:
            return None
        id_ptr = ctypes.c_wchar_p()
        hr = _com_call(dev, _VT_GET_ID, ctypes.c_long,
                       [ctypes.POINTER(ctypes.c_wchar_p)],
                       ctypes.byref(id_ptr))
        if hr != 0 or not id_ptr.value:
            return None
        endpoint_id = id_ptr.value
        ctypes.windll.ole32.CoTaskMemFree(id_ptr)
        return endpoint_id
    except Exception:
        return None
    finally:
        _release(dev)
        _release(enum)


def com_set_default_endpoint(endpoint_id, log=lambda m: None):
    """Set endpoint as default for all three roles via IPolicyConfig.
    Returns True only when every role call succeeded."""
    if os.name != "nt" or not endpoint_id:
        return False
    import ctypes
    policy = None
    try:
        policy = _co_create(_CLSID_POLICY, _IID_POLICY)
        ok = True
        for role in _ROLES:
            hr = _com_call(policy, _VT_SET_DEFAULT, ctypes.c_long,
                           [ctypes.c_wchar_p, ctypes.c_int],
                           endpoint_id, role)
            if hr != 0:
                ok = False
                log("SetDefaultEndpoint(%s, role %d) hr=0x%08x"
                    % (endpoint_id, role, hr & 0xFFFFFFFF))
        return ok
    except Exception as e:
        log("IPolicyConfig SetDefaultEndpoint failed: %s" % e)
        return False
    finally:
        _release(policy)


class DefaultDeviceGuard(object):
    """Snapshot / restore / enforce-real defaults. All COM and registry
    access is injectable so the logic is unit-tested with fakes."""

    def __init__(self, log=lambda m: None, data_dir=None,
                 get_default_id=None, set_default=None, endpoints=None):
        self.log = log
        self.data_dir = data_dir
        self._get_id = get_default_id or com_get_default_endpoint_id
        self._set = set_default or (lambda eid: com_set_default_endpoint(eid, log))
        self._endpoints = endpoints or registry_endpoints

    def endpoints_by_flow(self):
        renders, captures = self._endpoints()
        return {"render": renders, "capture": captures}

    def current_defaults(self):
        """{"render": {"id","name"}|None, "capture": ...} — name resolved
        from the registry endpoint list so virtual cables are recognisable
        even before PyAudio enumerates them."""
        by_flow = self.endpoints_by_flow()
        out = {}
        for flow in FLOWS:
            eid = None
            try:
                eid = self._get_id(flow)
            except Exception as e:
                self.log("reading default %s device failed: %s"
                         % (FLOW_LABEL[flow], e))
            if not eid:
                out[flow] = None
                continue
            match = next((e for e in by_flow[flow] if _id(e) == eid), None)
            out[flow] = {"id": eid,
                         "name": _name(match) if match else eid}
        return out

    def snapshot(self, save=True):
        snap = self.current_defaults()
        self.log("default devices before driver setup: playback=%r recording=%r"
                 % (_name(snap.get("render")) or "unknown",
                    _name(snap.get("capture")) or "unknown"))
        if save and self.data_dir:
            # Only persist a snapshot worth restoring to (real originals);
            # never overwrite a good original with a virtual-cable state.
            old = load_snapshot(snapshot_path(self.data_dir))
            merged = {}
            for flow in FLOWS:
                cur, prev = snap.get(flow), (old or {}).get(flow)
                merged[flow] = cur if (cur and not is_virtual_default(cur)) \
                    else (prev if prev and not is_virtual_default(prev) else cur)
            save_snapshot(snapshot_path(self.data_dir), merged, self.log)
        return snap

    def restore(self, before):
        """Driver-install path ONLY: apply plan_restore against the live
        defaults, restoring BOTH playback and recording to what they
        were before VB-Audio's setup ran. Returns (ok, [messages]).
        ok=False means a virtual cable is still the default PLAYBACK
        device (PC sound swallowed) or a restore call failed."""
        after = self.current_defaults()
        actions = plan_restore(before, after, self.endpoints_by_flow())
        messages, ok = [], True
        for flow, target, reason in actions:
            self.log("restoring default %s -> %r (%s)"
                     % (FLOW_LABEL[flow], _name(target), reason))
            if self._set(_id(target)):
                messages.append("Default %s restored to %s"
                                % (FLOW_LABEL[flow], _name(target)))
            else:
                ok = False
                messages.append(
                    "Could not restore default %s automatically — open "
                    "Windows Sound settings and set %s as default %s "
                    "(a virtual cable must not be the default)."
                    % (FLOW_LABEL[flow], _name(target), FLOW_LABEL[flow]))
                self.log(messages[-1])
        # Verify: a virtual cable must not remain the default PLAYBACK
        # device. (A virtual recording default is the user's choice —
        # never warned about, and the "PC sound" claim would be false.)
        now = self.current_defaults()
        if is_virtual_default(now.get("render")):
            ok = False
            msg = ("WARNING: default playback is still the virtual cable "
                   "%r — PC sound will go into the cable, not your "
                   "speakers. Use “Fix default device” in Lynvia or "
                   "Windows Sound settings." % _name(now.get("render")))
            if msg not in messages:
                messages.append(msg)
            self.log(msg)
        return ok, messages

    def enforce_real_defaults(self):
        """Host one-click fix / already-installed path (v1.0.3):
        PLAYBACK ONLY. If a virtual cable is the default playback
        device, restore the snapshotted original or the best real
        endpoint. The recording default is never read for a decision
        and never changed. Returns (ok, messages, defaults_after);
        ok=False only when playback is still hijacked afterwards."""
        before = None
        if self.data_dir:
            before = load_snapshot(snapshot_path(self.data_dir))
        after = self.current_defaults()
        actions = plan_fix_playback(before or {}, after,
                                    self.endpoints_by_flow())
        messages, ok = [], True
        for flow, target, reason in actions:
            self.log("fixing default %s -> %r (%s); recording default "
                     "left untouched" % (FLOW_LABEL[flow],
                                         _name(target), reason))
            if self._set(_id(target)):
                messages.append("Default playback restored to %s"
                                % _name(target))
            else:
                ok = False
                messages.append(
                    "Could not restore default playback automatically — "
                    "open Windows Sound settings and set %s as the "
                    "default playback device (a virtual cable must not "
                    "be the default playback device)."
                    % _name(target))
                self.log(messages[-1])
        now = self.current_defaults()
        if is_virtual_default(now.get("render")):
            ok = False
            msg = ("WARNING: default playback is still the virtual cable "
                   "%r — PC sound will go into the cable, not your "
                   "speakers. Use Windows Sound settings to pick your "
                   "real speakers/headset." % _name(now.get("render")))
            if msg not in messages:
                messages.append(msg)
            self.log(msg)
        return ok, messages, now

    # Clearer name for the playback-only fix; enforce_real_defaults is
    # kept for existing callers/tests.
    fix_playback_default = enforce_real_defaults
