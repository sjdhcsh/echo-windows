"""PowerShell 桥接：Windows.Media.Ocr 文字识别 + System.Speech 中文语音。
截图只写临时文件、用完立即删除，不保存、不上传。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading

IS_WINDOWS = sys.platform.startswith("win")
_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OCR_PS1 = os.path.join(_BASE, "scripts", "ocr.ps1")
SPEECH_PS1 = os.path.join(_BASE, "scripts", "speech.ps1")
CHECK_PS1 = os.path.join(_BASE, "scripts", "check.ps1")


class BridgeError(RuntimeError):
    pass


def ocr_scale(width: int, height: int) -> float:
    """OCR 前的缩放倍率：超大图缩小防超上限，小图放大提高中文识别率。"""
    longest = max(width, height)
    if longest > 4000:
        return 4000 / longest
    if longest < 1400:
        return 1.6
    return 1.0


def map_ocr_word(word: dict, left: int, top: int, scale: float) -> dict:
    """把 OCR 图片坐标换算回屏幕物理像素（left/top 可为负，多显示器）。"""
    return {
        "text": word.get("text", ""),
        "x": left + word.get("x", 0) / scale,
        "y": top + word.get("y", 0) / scale,
        "w": word.get("w", 0) / scale,
        "h": word.get("h", 0) / scale,
    }


def _powershell_cmd(script: str, *args: str) -> list:
    return ["powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", script, *args]


def ocr_region(rect: tuple, timeout: float = 25.0) -> dict:
    """对屏幕区域 (l,t,r,b) 做 OCR。
    返回 {'ok': bool, 'words': [{'text','x','y','w','h'}...], 'language': str,
          'error': str}，坐标已换算回屏幕物理像素。"""
    if not IS_WINDOWS:
        raise BridgeError("OCR 只能在 Windows 上运行")
    try:
        from PIL import ImageGrab
    except ImportError as e:
        raise BridgeError("缺少 Pillow，请运行启动脚本安装依赖") from e

    left, top, right, bottom = (int(v) for v in rect)
    width, height = right - left, bottom - top
    if width <= 10 or height <= 10:
        return {"ok": False, "words": [], "error": "识别区域太小"}
    scale = ocr_scale(width, height)

    img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
    if scale != 1.0:
        img = img.resize((max(1, int(width * scale)), max(1, int(height * scale))))
    if img.mode != "RGB":
        img = img.convert("RGB")

    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix="screenhelper_ocr_", suffix=".png")
        os.close(fd)
        img.save(tmp, format="PNG")
        data = _run_ocr_ps1(tmp, timeout)
        words = [map_ocr_word(w, left, top, scale)
                 for w in data.get("words", [])]
        return {"ok": bool(data.get("ok")), "words": words,
                "language": data.get("language", ""),
                "error": data.get("error", "")}
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def _run_ps1_json(script: str, args: tuple, timeout: float,
                  what: str) -> dict:
    """跑一个输出一行 JSON 的 PowerShell 脚本；所有失败都转成带中文
    说明的 BridgeError（超时/找不到 powershell/无输出/输出不是 JSON）。"""
    try:
        proc = subprocess.run(
            _powershell_cmd(script, *args),
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise BridgeError(
            f"{what}超时（{timeout:.0f} 秒没回应，已终止这次识别）。"
            "画面太复杂或系统正忙时偶尔会这样，稍等再试；"
            "一直超时就重启程序，控件识别（UIA）不受影响。") from e
    except (FileNotFoundError, OSError) as e:
        raise BridgeError(
            f"{what}启动失败：找不到或无法运行 powershell.exe（{e}）。"
            "请确认没有被安全软件禁用 PowerShell；"
            "这段时间可先用文字命令和控件点击。") from e
    out = (proc.stdout or "").strip()
    if not out:
        err = (proc.stderr or "").strip()[:300]
        raise BridgeError(f"{what}无输出（退出码 {proc.returncode}）：{err}")
    try:
        data = json.loads(out.splitlines()[-1])
    except (json.JSONDecodeError, ValueError) as e:
        raise BridgeError(
            f"{what}返回了无法解析的结果：{out.splitlines()[-1][:200]}") from e
    if not isinstance(data, dict):
        raise BridgeError(f"{what}返回格式不对，已忽略这次结果。")
    return data


def _run_ocr_ps1(image_path: str, timeout: float = 25.0) -> dict:
    return _run_ps1_json(OCR_PS1, ("-ImagePath", image_path), timeout, "OCR")


def environment_check(timeout: float = 20.0) -> dict:
    """只读环境自检：中文语音识别器、OCR 语言、PowerShell 版本。
    失败抛 BridgeError（带中文说明），调用方降级展示。"""
    if not IS_WINDOWS:
        raise BridgeError("环境自检只能在 Windows 上运行")
    return _run_ps1_json(CHECK_PS1, (), timeout, "环境自检")


def ocr_image_file(path: str, timeout: float = 25.0) -> dict:
    """对本地图片文件做 OCR（提取图片文字）。返回同 ocr_region 结构，
    坐标为图片内像素。图片不上传，只在本机识别。"""
    if not IS_WINDOWS:
        raise BridgeError("OCR 只能在 Windows 上运行")
    if not path or not os.path.exists(path):
        return {"ok": False, "words": [], "error": "图片文件不存在"}
    data = _run_ocr_ps1(os.path.abspath(path), timeout)
    return {"ok": bool(data.get("ok")), "words": data.get("words", []),
            "language": data.get("language", ""),
            "error": data.get("error", "")}



def _run_ps_command(command: str, timeout: float = 20.0) -> str:
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-Command", command],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise BridgeError((proc.stderr or proc.stdout or "PowerShell 失败")
                          .strip()[:300])
    return proc.stdout


def list_microphones() -> list:
    """列出录音设备 [(endpoint_id, 名字)]。非 Windows 返回空。"""
    if not IS_WINDOWS:
        return []
    out = _run_ps_command(
        "Get-PnpDevice -Class AudioEndpoint -Status OK | "
        "Where-Object { $_.InstanceId -like '*{0.0.1.00000000}*' } | "
        "Select-Object FriendlyName, InstanceId | ConvertTo-Json -Compress")
    data = json.loads(out or "[]")
    if isinstance(data, dict):
        data = [data]
    mics = []
    for d in data:
        inst = str(d.get("InstanceId", ""))
        # SWD\MMDEVAPI\{0.0.1.00000000}.{guid} -> {0.0.1.00000000}.{guid}
        endpoint = inst.split("\\")[-1] if "\\" in inst else inst
        name = str(d.get("FriendlyName", "")).strip()
        if endpoint and name:
            mics.append((endpoint, name))
    return mics


_POLICY_PS = r"""
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[Guid("F8679F50-850A-41CF-9C72-430F290290C8"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPolicyConfig {
    int GetMixFormat(string id, IntPtr f);
    int GetDeviceFormat(string id, int def, IntPtr f);
    int ResetDeviceFormat(string id);
    int SetDeviceFormat(string id, IntPtr a, IntPtr b);
    int GetProcessingPeriod(string id, int def, IntPtr a, IntPtr b);
    int SetProcessingPeriod(string id, IntPtr a);
    int GetShareMode(string id, IntPtr a);
    int SetShareMode(string id, IntPtr a);
    int GetPropertyValue(string id, IntPtr a, IntPtr b);
    int SetPropertyValue(string id, IntPtr a, IntPtr b);
    int SetDefaultEndpoint(string id, int role);
    int SetEndpointVisibility(string id, int visible);
}
[ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")]
class PolicyConfigClient { }
public class MicSwitch {
    public static void SetDefault(string id) {
        var cfg = (IPolicyConfig)new PolicyConfigClient();
        for (int role = 0; role < 3; role++) cfg.SetDefaultEndpoint(id, role);
    }
}
'@
[MicSwitch]::SetDefault('__ENDPOINT__')
"""


def set_default_microphone(endpoint_id: str) -> None:
    """把某麦克风设为 Windows 默认录音设备（语音识别只认默认设备）。"""
    if not IS_WINDOWS:
        raise BridgeError("只能在 Windows 上切换麦克风")
    safe = endpoint_id.replace("'", "")
    _run_ps_command(_POLICY_PS.replace("__ENDPOINT__", safe))


class SpeechBridge:
    """启动 speech.ps1 子进程，逐行读 JSON 识别结果。
    on_result(text, confidence, alternates)，on_error(message)，
    on_rejected() 识别失败（没听清），on_crash(message) 进程意外退出。
    意外退出时自动重启（退避，最多 MAX_RESTARTS 次）；主动 stop/换词表不重启。"""

    MAX_RESTARTS = 5

    def __init__(self, on_result, on_error, on_ready=None,
                 on_rejected=None, on_crash=None):
        self.on_result = on_result
        self.on_error = on_error
        self.on_ready = on_ready
        self.on_rejected = on_rejected
        self.on_crash = on_crash
        self.proc = None
        self._reader = None
        self._targets_file = None
        self._targets = None
        self._want_running = False   # 用户是否希望语音开着
        self._generation = 0         # 每次 start/stop 递增，旧 reader 失效
        self._restarts = 0
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, targets: list | None = None) -> None:
        if not IS_WINDOWS:
            raise BridgeError("语音识别只能在 Windows 上运行")
        with self._lock:
            self._want_running = True
            self._targets = list(targets) if targets else None
            self._restarts = 0
            self._spawn_locked()

    def _spawn_locked(self) -> None:
        self._kill_proc_locked()
        self._generation += 1
        gen = self._generation
        args = []
        if self._targets:
            fd, self._targets_file = tempfile.mkstemp(
                prefix="screenhelper_targets_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(self._targets[:80]))
            args = ["-TargetsFile", self._targets_file]
        try:
            self.proc = subprocess.Popen(
                _powershell_cmd(SPEECH_PS1, *args),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (FileNotFoundError, OSError) as e:
            if self._targets_file:
                try:
                    os.remove(self._targets_file)
                except OSError:
                    pass
                self._targets_file = None
            raise BridgeError(
                f"语音启动失败：找不到或无法运行 powershell.exe（{e}）。"
                "请确认没有被安全软件禁用 PowerShell；"
                "这段时间可先用文字命令。") from e
        self._reader = threading.Thread(
            target=self._read_loop, args=(self.proc, gen), daemon=True,
            name="speech-reader")
        self._reader.start()

    def _read_loop(self, proc, gen: int):
        fatal_error = ""
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = data.get("type")
                if kind == "ready":
                    self._restarts = 0
                    if self.on_ready:
                        self.on_ready(data.get("recognizer", ""))
                elif kind == "result":
                    self.on_result(data.get("text", ""),
                                   float(data.get("confidence", 0)),
                                   data.get("alternates", []))
                elif kind == "rejected":
                    if self.on_rejected:
                        self.on_rejected()
                elif kind == "error":
                    fatal_error = data.get("error", "语音识别出错")
                    code = data.get("code", "")
                    if code:
                        fatal_error = f"[{code}] {fatal_error}"
                    self.on_error(fatal_error)
        except Exception:
            pass
        # 进程结束：判断是主动停止、换词表重启，还是崩溃
        with self._lock:
            if gen != self._generation or not self._want_running:
                return
            if fatal_error:
                # 已明确报错（如没有中文识别器），重启也没用
                self._want_running = False
                return
            code = proc.poll()
            err = ""
            try:
                err = (proc.stderr.read() or "").strip()
            except Exception:
                pass
            if self._restarts >= self.MAX_RESTARTS:
                self._want_running = False
                self.on_error(
                    f"语音进程反复退出（代码 {code}），已停止自动恢复。"
                    f"{err[:200]} 可点“开始语音”重试，或先用文字命令。")
                return
            self._restarts += 1
            delay = min(2 ** self._restarts, 15)
            if self.on_crash:
                self.on_crash(
                    f"语音进程意外退出（代码 {code}），{delay} 秒后自动恢复"
                    f"（第 {self._restarts}/{self.MAX_RESTARTS} 次）。")
        threading.Timer(delay, self._respawn, args=(gen,)).start()

    def _respawn(self, gen: int):
        with self._lock:
            if gen != self._generation or not self._want_running:
                return
            try:
                self._spawn_locked()
            except Exception as e:
                self._want_running = False
                self.on_error(f"语音进程恢复失败：{e}")

    def _kill_proc_locked(self) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        if self._targets_file:
            try:
                os.remove(self._targets_file)
            except OSError:
                pass
            self._targets_file = None

    def stop(self) -> None:
        with self._lock:
            self._want_running = False
            self._generation += 1
            self._kill_proc_locked()


class Speaker:
    """朗读（Windows SAPI，经 PowerShell）。文本走环境变量，不拼进命令，
    避免引号/注入问题；可随时停止。"""

    def __init__(self):
        self.proc = None

    def speak(self, text: str) -> None:
        if not IS_WINDOWS:
            raise BridgeError("朗读只能在 Windows 上运行")
        self.stop()
        env = dict(os.environ, NAIWA_TTS_TEXT=(text or "")[:2000])
        script = ("Add-Type -AssemblyName System.Speech; "
                  "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  "$s.Speak($env:NAIWA_TTS_TEXT)")
        try:
            self.proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive",
                 "-Command", script],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (FileNotFoundError, OSError) as e:
            raise BridgeError(f"朗读启动失败：无法运行 powershell.exe（{e}）") from e

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None
