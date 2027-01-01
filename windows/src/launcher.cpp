// Lynvia.exe — tiny native launcher + watchdog.
// Starts the embedded Python host (no console), restarts it after a crash
// with backoff, and stops for good on a clean quit (exit code 0).
#include <windows.h>
#include <string>

static std::wstring exeDir() {
    wchar_t buf[MAX_PATH];
    GetModuleFileNameW(nullptr, buf, MAX_PATH);
    std::wstring p(buf);
    size_t slash = p.find_last_of(L"\\/");
    return slash == std::wstring::npos ? L"." : p.substr(0, slash);
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, LPWSTR, int) {
    std::wstring dir = exeDir();
    std::wstring pythonw = dir + L"\\runtime\\pythonw.exe";
    std::wstring script = dir + L"\\app\\main.pyw";
    std::wstring args;
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    for (int i = 1; i < argc; i++) {
        args += L" \"";
        args += argv[i];
        args += L"\"";
    }
    if (GetFileAttributesW(pythonw.c_str()) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(nullptr,
            L"Lynvia runtime is missing (runtime\\pythonw.exe).\n"
            L"Please reinstall Lynvia.",
            L"Lynvia", MB_OK | MB_ICONERROR);
        return 1;
    }
    int backoffSec = 2;
    for (;;) {
        std::wstring cmd = L"\"" + pythonw + L"\" \"" + script + L"\"" + args;
        STARTUPINFOW si = {sizeof(si)};
        PROCESS_INFORMATION pi = {};
        DWORD started = GetTickCount();
        if (!CreateProcessW(nullptr, &cmd[0], nullptr, nullptr, FALSE,
                            CREATE_NO_WINDOW, nullptr, dir.c_str(), &si, &pi)) {
            MessageBoxW(nullptr, L"Could not start the Lynvia host.",
                        L"Lynvia", MB_OK | MB_ICONERROR);
            return 1;
        }
        WaitForSingleObject(pi.hProcess, INFINITE);
        DWORD code = 0;
        GetExitCodeProcess(pi.hProcess, &code);
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
        if (code == 0) return 0;  // clean quit from tray/menu
        DWORD ranMs = GetTickCount() - started;
        if (ranMs > 60000) backoffSec = 2;
        Sleep(backoffSec * 1000);
        if (backoffSec < 30) backoffSec *= 2;
    }
}
