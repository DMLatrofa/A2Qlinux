/* frame_hook_test.exe - does a2qlinux/bin/version.dll paint the edge of Questlog's window dark, and only that?
 *
 * Opens a window like Questlog's main one (its class, a sizing frame, content
 * up to the top), one like an overlay, one with a title bar drawn by Wine and
 * one of another class, fills their content red and reads the colour of the
 * left, right and bottom edge. Run by bridge/tests/run_frame_hook_test.py. */
#include <windows.h>
#include <stdio.h>

#define DARK RGB(0x12, 0x12, 0x12)
#define RED RGB(255, 0, 0)

/* As Chromium does for a window without a system title bar: the frame stays at the sides and the bottom. */
static LRESULT CALLBACK to_the_top(HWND w, UINT message, WPARAM wp, LPARAM lp)
{
    if (message == WM_NCCALCSIZE && wp) {
        RECT *r = &((NCCALCSIZE_PARAMS *)lp)->rgrc[0];
        LONG top = r->top;
        LRESULT result = DefWindowProcW(w, message, wp, lp);
        r->top = top;
        return result;
    }
    return DefWindowProcW(w, message, wp, lp);
}

/* A window as Wine draws it, title bar included. */
static LRESULT CALLBACK plain(HWND w, UINT message, WPARAM wp, LPARAM lp)
{
    return DefWindowProcW(w, message, wp, lp);
}

static HWND window(const WCHAR *class_name, WNDPROC proc, DWORD ex, int x)
{
    WNDCLASSW wc = {0};
    wc.lpfnWndProc = proc;
    wc.hInstance = GetModuleHandleW(NULL);
    wc.lpszClassName = class_name;
    wc.hbrBackground = CreateSolidBrush(RED);
    RegisterClassW(&wc);
    HWND w = CreateWindowExW(ex, class_name, L"Questlog", WS_OVERLAPPEDWINDOW, x, 20, 200, 200, NULL, NULL,
                             wc.hInstance, NULL);
    SetWindowLongPtrW(w, GWLP_WNDPROC, (LONG_PTR)proc);
    SetWindowPos(w, NULL, 0, 0, 0, 0, SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
    ShowWindow(w, SW_SHOWNA);
    return w;
}

static void settle(void)
{
    MSG msg;
    for (int i = 0; i < 20; i++) {
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE))
            DispatchMessageW(&msg);
        Sleep(10);
    }
}

/* "dark", "light" (no edge pixel dark) or "mixed"; "content lost" when the content is not red any more. */
static const char *edge(HWND w)
{
    RECT r, c;
    GetWindowRect(w, &r);
    GetClientRect(w, &c);
    MapWindowPoints(w, NULL, (POINT *)&c, 2);
    int width = r.right - r.left, height = r.bottom - r.top, side = c.left - r.left, dark = 0, all = 0;
    HDC dc = GetWindowDC(w);
    for (int i = 0; i < side; i++) {
        dark += GetPixel(dc, i, height / 2) == DARK;
        dark += GetPixel(dc, width - 1 - i, height / 2) == DARK;
        dark += GetPixel(dc, width / 2, height - 1 - i) == DARK;
        all += 3;
    }
    int content = GetPixel(dc, side, height / 2) == RED && GetPixel(dc, width - 1 - side, height / 2) == RED
               && GetPixel(dc, width / 2, height - 1 - side) == RED
               && GetPixel(dc, width / 2, c.top - r.top) == RED;
    ReleaseDC(w, dc);
    return !all ? "no edge" : !content ? "content lost" : dark == all ? "dark" : dark ? "mixed" : "light";
}

int main(void)
{
    DWORD unused;
    GetFileVersionInfoSizeW(L"kernel32.dll", &unused);         /* keeps the import of version.dll */
    HWND main = window(L"Chrome_WidgetWin_1", to_the_top, 0, 10);
    HWND overlay = window(L"Chrome_WidgetWin_1", to_the_top, WS_EX_NOACTIVATE, 220);
    HWND titled = window(L"Chrome_WidgetWin_1", plain, 0, 430);
    HWND other = window(L"Other", to_the_top, 0, 640);
    settle();
    printf("main %s, overlay %s, titled %s, other %s\n", edge(main), edge(overlay), edge(titled), edge(other));
    SetWindowPos(main, NULL, 0, 0, 260, 240, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
    settle();
    printf("resized %s\n", edge(main));
    SetWindowTextW(main, L"Questlog 2");
    settle();
    printf("retitled %s\n", edge(main));
    SendMessageW(main, WM_SETICON, ICON_SMALL, (LPARAM)LoadIconW(NULL, (LPCWSTR)IDI_WARNING));
    settle();
    printf("new icon %s\n", edge(main));
    SetForegroundWindow(main);
    settle();
    printf("activated %s\n", edge(main));
    SetForegroundWindow(other);
    settle();
    printf("deactivated %s\n", edge(main));
    fflush(stdout);
    ExitProcess(0);
}
