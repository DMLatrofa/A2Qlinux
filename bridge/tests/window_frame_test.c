/* In a throwaway prefix, run a copy named Questlog.exe beside questlog_ctl.exe.
 * Stand in for Electron's hidden main window, overlay and tray host, answering
 * the same hide request as version.dll without needing an actual tray. */
#include <windows.h>
#include <stdio.h>

static HWND refreshed;

static LRESULT CALLBACK observe(HWND w, UINT message, WPARAM wp, LPARAM lp)
{
    if (message == WM_WINDOWPOSCHANGED && (((WINDOWPOS *)lp)->flags & SWP_FRAMECHANGED))
        refreshed = w;
    return DefWindowProcW(w, message, wp, lp);
}

static HANDLE tray_event(const WCHAR *name)
{
    WCHAR key[96];
    wsprintfW(key, L"Local\\a2qlinux-tray-%lu-%s", GetCurrentProcessId(), name);
    return CreateEventW(NULL, FALSE, FALSE, key);
}

static HWND window(const WCHAR *class_name, DWORD ex)
{
    WNDCLASSW wc = {0};
    wc.lpfnWndProc = observe;
    wc.hInstance = GetModuleHandleW(NULL);
    wc.lpszClassName = class_name;
    RegisterClassW(&wc);
    return CreateWindowExW(ex, class_name, L"Questlog", WS_OVERLAPPEDWINDOW, 10, 20, 800, 600,
                           NULL, NULL, wc.hInstance, NULL);
}

static int run_ctl(WCHAR *command, HANDLE hide, HANDLE done)
{
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi;
    DWORD code;
    int asked = 0;
    si.cb = sizeof(si);
    if (!CreateProcessW(NULL, command, NULL, NULL, FALSE, 0, NULL, NULL, &si, &pi))
        return 0;
    CloseHandle(pi.hThread);
    HANDLE wait[] = {pi.hProcess, hide};
    for (;;) {
        DWORD result = MsgWaitForMultipleObjects(2, wait, FALSE, 15000, QS_ALLINPUT);
        if (result == WAIT_OBJECT_0)
            break;
        if (result == WAIT_OBJECT_0 + 1) {
            asked = 1;
            SetEvent(done);
        } else if (result == WAIT_OBJECT_0 + 2) {
            MSG msg;
            while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE))
                DispatchMessageW(&msg);
        } else {
            CloseHandle(pi.hProcess);
            return 0;
        }
    }
    int ok = asked && GetExitCodeProcess(pi.hProcess, &code) && !code;
    CloseHandle(pi.hProcess);
    return ok;
}

int main(void)
{
    HANDLE hide = tray_event(L"hide"), done = tray_event(L"done"), failed = tray_event(L"failed");
    HWND host = window(L"Electron_NotifyIconHostWindow", 0);
    HWND main = window(L"Chrome_WidgetWin_1", 0);
    HWND overlay = window(L"Chrome_WidgetWin_1", WS_EX_NOACTIVATE);
    LONG original = GetWindowLongW(main, GWL_STYLE);
    LONG frame = WS_CAPTION | WS_THICKFRAME;
    RECT before, after;
    WCHAR plain[] = L"questlog_ctl.exe hide-tray";
    WCHAR ambiguous[] = L"questlog_ctl.exe hide-tray-borderless";
    WCHAR enabled[] = L"questlog_ctl.exe hide-tray-borderless";
    int ok = hide && done && failed && host && main && overlay && (original & frame) == frame
             && GetWindowRect(main, &before) && run_ctl(plain, hide, done)
             && GetWindowLongW(main, GWL_STYLE) == original;
    HWND other = window(L"Chrome_WidgetWin_1", 0);
    ok = ok && other && run_ctl(ambiguous, hide, done) && GetWindowLongW(main, GWL_STYLE) == original
         && GetWindowLongW(other, GWL_STYLE) == original && DestroyWindow(other);
    refreshed = NULL;
    ok = ok && run_ctl(enabled, hide, done) && refreshed == main
         && GetWindowLongW(main, GWL_STYLE) == (original & ~frame)
         && GetWindowRect(main, &after) && EqualRect(&before, &after)
         && GetWindowLongW(overlay, GWL_STYLE) == original && GetWindowLongW(host, GWL_STYLE) == original;
    printf("Questlog window frame: %s\n", ok ? "PASS" : "FAIL");
    fflush(stdout);
    ExitProcess(ok ? 0 : 1);
}
