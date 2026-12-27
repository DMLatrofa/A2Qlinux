/* version.dll - tells Questlog the game is minimized while the desktop's active window is not one of Wine's.
 *
 * Questlog places its overlays (meter, timers, tracker, map, Black Market
 * Cards) above the game while the game is in front; when another window is
 * in front it only lowers them beneath it in the window order, and it hides
 * them altogether when the game's window is minimized (IsIconic, asked every
 * 100 ms in its main process: "hud hidden, game window minimized or empty").
 * Under Wine on a Linux desktop the lowering has no effect: the overlays are
 * unmanaged (override-redirect) X windows, which the compositor draws above
 * every window that is not Wine's, whatever their order inside Wine. So they
 * stay over a browser or terminal (docs/ARCHITECTURE.md §6.12, issue #3).
 * The launcher follows the desktop's active window through X11 and passes
 * "in" (a Wine window is active) or "out" (anything else) over the capture
 * bridge; while it is "out", this DLL's IsIconic answers yes for windows of
 * other processes - the game's - so Questlog hides its overlays by its own
 * logic, and shows them again by it once a Wine window is active. Nothing
 * else changes: the game and the other programs in the prefix are not touched
 * and Questlog's own windows always get the real answer.
 *
 * How it gets into Questlog's main process: Questlog.exe imports VERSION.dll,
 * so a version.dll beside it, with WINEDLLOVERRIDES=version=n,b in Questlog's
 * environment only, is loaded instead of Wine's. It passes every one of
 * version.dll's 16 functions on to the real one in system32. Only in the main
 * process (no --type= on its command line) and only when Questlog was started
 * by A2Qlinux (QUESTLOG_PROTON_BRIDGE set) does it replace user32's IsIconic:
 * the first 12 bytes become a jump to fake_iconic, written while version.dll
 * is loaded, when Questlog's other threads do not exist yet. Questlog calls
 * user32 through koffi, which looks the function up with GetProcAddress, so
 * only a replacement of the function itself reaches it. The replacement is
 * refused, and logged, when user32's export table shows less than 12 bytes
 * before the next exported function (Wine 9 to 11 and Proton have 48).
 *
 * Without the launcher (no connection) every answer is the real one. Lines in
 * Questlog's log (proton-stream/questlog.log) start with "[a2qlinux] focus".
 *
 * The same main process also hides or shows Questlog's own tray icon when
 * questlog_ctl.exe asks (hide-tray, show-tray). The request has to be made
 * from inside Questlog's process: GE-Proton keeps a program's tray icons in
 * that program's own process (its StatusNotifierItem tray in win32u, used
 * when the desktop has a StatusNotifierWatcher, as KDE does), so a change
 * asked from another process finds no icon. Elsewhere explorer.exe keeps
 * them, which answers a call from any process, this one included. The
 * request is a pair of named events per process, TRAY_EVENT with the
 * process id and "hide" or "show"; the answer is the event "done" or
 * "failed" (docs/ARCHITECTURE.md §6.2).
 *
 * In the main process and in Questlog's page processes (--type=renderer) it
 * also makes Wine's dwrite.dll stop offering IDWriteFontFace5, the interface
 * for variable fonts: Wine has it but ignores the weight and width asked
 * for, so all of Questlog's text came out thin and narrow. Without it
 * Chromium draws such fonts with its own code, correctly
 * (docs/ARCHITECTURE.md §6.14).
 *
 * In the main process it also paints the strip Wine leaves around Questlog's
 * window dark instead of white (docs/ARCHITECTURE.md §6.15). */
#include <winsock2.h>
#include <windows.h>
#include <shellapi.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#define HOOK_SIGNATURE "a2qlinux focus hook"
#define PATCH_BYTES 12
#define RETRY_MS 2000
#define TRAY_EVENT L"Local\\a2qlinux-tray-%lu-%s"   /* also in questlog_ctl.c */
#define TRAY_ICON_ID 3                                /* Electron's first icon; also in questlog_ctl.c */

static const char signature[] = HOOK_SIGNATURE;   /* the launcher recognises its own file by it */

/* ---------------------------------------------------------------- version.dll's functions */

static const char *const names[16] = {
    "GetFileVersionInfoA", "GetFileVersionInfoExA", "GetFileVersionInfoExW", "GetFileVersionInfoSizeA",
    "GetFileVersionInfoSizeExA", "GetFileVersionInfoSizeExW", "GetFileVersionInfoSizeW", "GetFileVersionInfoW",
    "VerFindFileA", "VerFindFileW", "VerInstallFileA", "VerInstallFileW", "VerLanguageNameA",
    "VerLanguageNameW", "VerQueryValueA", "VerQueryValueW"};
FARPROC forward[16];

/* Each export jumps to the real function with its arguments untouched (focus_hook.def names them). */
#define PASS(i, name) __attribute__((naked)) void pass_##name(void) { __asm__("jmp *%0" :: "m"(forward[i])); }
PASS(0, GetFileVersionInfoA) PASS(1, GetFileVersionInfoExA) PASS(2, GetFileVersionInfoExW)
PASS(3, GetFileVersionInfoSizeA) PASS(4, GetFileVersionInfoSizeExA) PASS(5, GetFileVersionInfoSizeExW)
PASS(6, GetFileVersionInfoSizeW) PASS(7, GetFileVersionInfoW) PASS(8, VerFindFileA) PASS(9, VerFindFileW)
PASS(10, VerInstallFileA) PASS(11, VerInstallFileW) PASS(12, VerLanguageNameA) PASS(13, VerLanguageNameW)
PASS(14, VerQueryValueA) PASS(15, VerQueryValueW)

static void focus_log(const char *fmt, ...)
{
    char line[400];
    va_list args;
    va_start(args, fmt);
    vsnprintf(line, sizeof line, fmt, args);
    va_end(args);
    fprintf(stderr, "[a2qlinux] focus: %s\n", line);
    fflush(stderr);
}

static int load_real_version(void)
{
    WCHAR path[MAX_PATH];
    HMODULE real;
    int i;
    UINT n = GetSystemDirectoryW(path, MAX_PATH - 16);
    if (!n || n >= MAX_PATH - 16)
        return 0;
    lstrcatW(path, L"\\version.dll");
    real = LoadLibraryW(path);
    if (!real)
        return 0;
    for (i = 0; i < 16; i++)
        forward[i] = GetProcAddress(real, names[i]);
    return 1;
}

/* ---------------------------------------------------------------- the replacement */

static volatile LONG outside;                 /* 1 while the desktop's active window is not Wine's */

/* IsIconic as Windows and Wine define it (WS_MINIMIZE in the window's style),
 * except that a window of another process counts as minimized while "out". */
static BOOL WINAPI fake_iconic(HWND window)
{
    DWORD pid = 0;
    if (outside && window && GetWindowThreadProcessId(window, &pid) && pid && pid != GetCurrentProcessId())
        return TRUE;
    return (GetWindowLongW(window, GWL_STYLE) & WS_MINIMIZE) != 0;
}

/* Bytes from `target` to the next exported function of `module`: how much may be overwritten. */
static SIZE_T room_after(HMODULE module, BYTE *target)
{
    BYTE *base = (BYTE *)module;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXPORT];
    IMAGE_EXPORT_DIRECTORY *exports = (IMAGE_EXPORT_DIRECTORY *)(base + dir.VirtualAddress);
    DWORD *functions = (DWORD *)(base + exports->AddressOfFunctions);
    DWORD own = (DWORD)(target - base), next = 0;
    DWORD i;
    for (i = 0; i < exports->NumberOfFunctions; i++) {
        DWORD rva = functions[i];
        if (rva > own && (!next || rva < next) && (rva < dir.VirtualAddress || rva >= dir.VirtualAddress + dir.Size))
            next = rva;
    }
    return next ? next - own : 0;
}

static int replace_iconic(void)
{
    HMODULE user32 = LoadLibraryW(L"user32.dll");
    BYTE *target = user32 ? (BYTE *)GetProcAddress(user32, "IsIconic") : NULL;
    SIZE_T room;
    DWORD old;

    if (!target) {
        focus_log("user32's IsIconic not found; Questlog's overlays stay over other programs");
        return 0;
    }
    room = room_after(user32, target);
    if (room < PATCH_BYTES) {
        focus_log("user32's IsIconic has %lu bytes before the next function, %d needed; not replaced, Questlog's "
                  "overlays stay over other programs", (unsigned long)room, PATCH_BYTES);
        return 0;
    }
    if (!VirtualProtect(target, PATCH_BYTES, PAGE_EXECUTE_READWRITE, &old)) {
        focus_log("could not make IsIconic writable (error %lu)", GetLastError());
        return 0;
    }
    target[0] = 0x48;                                      /* mov rax, fake_iconic */
    target[1] = 0xB8;
    *(void **)(target + 2) = (void *)fake_iconic;
    target[10] = 0xFF;                                     /* jmp rax */
    target[11] = 0xE0;
    VirtualProtect(target, PATCH_BYTES, old, &old);
    FlushInstructionCache(GetCurrentProcess(), target, PATCH_BYTES);
    return 1;
}

/* ---------------------------------------------------------------- the launcher's answers */

struct bridge {
    char host[64];
    unsigned short port;
    char token[129];
};

static int read_bridge(struct bridge *b)
{
    char value[512], *colon1, *colon2;
    DWORD n = GetEnvironmentVariableA("QUESTLOG_PROTON_BRIDGE", value, sizeof value);
    if (n == 0 || n >= sizeof value)
        return 0;
    colon1 = strchr(value, ':');
    colon2 = colon1 ? strchr(colon1 + 1, ':') : NULL;
    if (!colon2 || strchr(colon2 + 1, ':') || colon1 - value >= (int)sizeof b->host
        || strlen(colon2 + 1) >= sizeof b->token)
        return 0;
    *colon1 = *colon2 = 0;
    strcpy(b->host, value);
    b->port = (unsigned short)atoi(colon1 + 1);
    strcpy(b->token, colon2 + 1);
    return b->port != 0;
}

/* One connection: "QLPB2 <token> focus", then a line "in" or "out" now and on every change. */
static void follow(const struct bridge *b)
{
    struct sockaddr_in server;
    char hello[200], line[16];
    int len = 0;
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET)
        return;
    memset(&server, 0, sizeof server);
    server.sin_family = AF_INET;
    server.sin_port = htons(b->port);
    server.sin_addr.s_addr = inet_addr(b->host);
    snprintf(hello, sizeof hello, "QLPB2 %s focus\n", b->token);
    if (connect(s, (struct sockaddr *)&server, sizeof server) == 0
        && send(s, hello, (int)strlen(hello), 0) == (int)strlen(hello)) {
        char c;
        while (recv(s, &c, 1, 0) == 1) {
            if (c != '\n') {
                if (len < (int)sizeof line - 1)
                    line[len++] = c;
                continue;
            }
            line[len] = 0;
            len = 0;
            if (!strcmp(line, "out"))
                InterlockedExchange(&outside, 1);
            else if (!strcmp(line, "in"))
                InterlockedExchange(&outside, 0);
        }
    }
    closesocket(s);
    InterlockedExchange(&outside, 0);      /* without the launcher: the real answer */
}

static DWORD WINAPI follow_thread(void *arg)
{
    struct bridge b;
    WSADATA data;
    int told = 0;
    (void)arg;
    if (!read_bridge(&b) || WSAStartup(MAKEWORD(2, 2), &data) != 0) {
        focus_log("no capture bridge to follow; Questlog's overlays stay over other programs");
        return 0;
    }
    for (;;) {
        follow(&b);
        if (!told) {
            focus_log("the launcher's focus connection ended or could not be made; retrying every %d s",
                      RETRY_MS / 1000);
            told = 1;
        }
        Sleep(RETRY_MS);
    }
}

/* ---------------------------------------------------------------- Questlog's tray icon */

struct hosts {
    HWND found[8];
    int count;
};

/* This process's Electron_NotifyIconHostWindow windows: the owners of its tray icons. */
static BOOL CALLBACK own_host(HWND w, LPARAM param)
{
    struct hosts *h = (struct hosts *)param;
    WCHAR class_name[64];
    DWORD pid = 0;
    GetWindowThreadProcessId(w, &pid);
    if (pid == GetCurrentProcessId() && h->count < 8 && GetClassNameW(w, class_name, 64)
        && !wcscmp(class_name, L"Electron_NotifyIconHostWindow"))
        h->found[h->count++] = w;
    return TRUE;
}

/* shell32's Shell_NotifyIconW, looked up on first use, not imported: an import would load shell32 while
 * version.dll itself is being loaded, early in Questlog's start. Two threads may look it up at once; both
 * store the same address. */
typedef BOOL (WINAPI *notify_icon_fn)(DWORD, NOTIFYICONDATAW *);
static notify_icon_fn real_notify_icon;

static notify_icon_fn notify_icon(void)
{
    if (!real_notify_icon) {
        HMODULE shell32 = LoadLibraryW(L"shell32.dll");
        real_notify_icon = shell32 ? (notify_icon_fn)(void *)GetProcAddress(shell32, "Shell_NotifyIconW") : NULL;
    }
    return real_notify_icon;
}

/* Questlog's Shell_NotifyIconW: an icon is added already hidden (NIS_HIDDEN), so it never shows; every
 * other call goes through unchanged. show-tray still brings it back (NIM_MODIFY clears NIS_HIDDEN). */
static BOOL WINAPI add_hidden(DWORD message, NOTIFYICONDATAW *nid)
{
    notify_icon_fn real = notify_icon();
    if (!real)
        return FALSE;
    if (message == NIM_ADD && nid && nid->cbSize >= NOTIFYICONDATAW_V2_SIZE && nid->cbSize <= sizeof(NOTIFYICONDATAW)) {
        NOTIFYICONDATAW copy;
        memset(&copy, 0, sizeof(copy));
        memcpy(&copy, nid, nid->cbSize);
        copy.uFlags |= NIF_STATE;
        copy.dwState |= NIS_HIDDEN;
        copy.dwStateMask |= NIS_HIDDEN;
        return real(message, &copy);
    }
    return real(message, nid);
}

/* Point Questlog.exe's delay-import slot for shell32!Shell_NotifyIconW at add_hidden. Electron loads shell32
 * lazily, so the slot holds the delay-load stub until the first call; run before Questlog's own code, this
 * replaces it, and the stub is never run for that function. Found by name, so a Questlog update that moves
 * it does not matter; 0 when Questlog.exe has no such slot. */
static int hide_icon_on_add(void)
{
    BYTE *base = (BYTE *)GetModuleHandleW(NULL);
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT];
    if (!dir.VirtualAddress)
        return 0;
    for (IMAGE_DELAYLOAD_DESCRIPTOR *d = (void *)(base + dir.VirtualAddress); d->DllNameRVA; d++) {
        if (!(d->Attributes.AllAttributes & 1) || lstrcmpiA((char *)(base + d->DllNameRVA), "shell32.dll"))
            continue;                                   /* only RVA-based descriptors (all of today's) */
        ULONGLONG *names = (ULONGLONG *)(base + d->ImportNameTableRVA);
        ULONGLONG *slots = (ULONGLONG *)(base + d->ImportAddressTableRVA);
        for (int i = 0; names[i]; i++) {
            DWORD old;
            if (IMAGE_SNAP_BY_ORDINAL64(names[i])
                || strcmp((char *)((IMAGE_IMPORT_BY_NAME *)(base + (DWORD)names[i]))->Name, "Shell_NotifyIconW"))
                continue;
            if (!VirtualProtect(&slots[i], sizeof(slots[i]), PAGE_READWRITE, &old))
                return 0;
            slots[i] = (ULONGLONG)add_hidden;
            VirtualProtect(&slots[i], sizeof(slots[i]), old, &old);
            return 1;
        }
    }
    return 0;
}

/* ---------------------------------------------------------------- dark window frame */

#define FRAME_COLOUR RGB(0x12, 0x12, 0x12)     /* the background Questlog gives its own windows */
static HBRUSH frame_brush;

/* One of Questlog's framed windows, as opposed to its overlays and Electron's helper windows. */
static int has_frame(HWND w)
{
    WCHAR class_name[32];
    return (GetWindowLongW(w, GWL_STYLE) & WS_THICKFRAME)
        && !(GetWindowLongW(w, GWL_EXSTYLE) & (WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW))
        && GetClassNameW(w, class_name, 32) && !wcscmp(class_name, L"Chrome_WidgetWin_1");
}

/* Fill what lies between the window's edge and its content. */
static void paint_frame(HWND w)
{
    RECT all, inner;
    HDC dc;
    if (!GetWindowRect(w, &all) || !GetClientRect(w, &inner) || IsRectEmpty(&inner) || !(dc = GetWindowDC(w)))
        return;
    MapWindowPoints(w, NULL, (POINT *)&inner, 2);
    if (inner.top - all.top >= GetSystemMetrics(SM_CYCAPTION)) {
        ReleaseDC(w, dc);                  /* a title bar drawn by Wine: not a window Questlog draws to its top */
        return;
    }
    OffsetRect(&inner, -all.left, -all.top);
    OffsetRect(&all, -all.left, -all.top);
    ExcludeClipRect(dc, inner.left, inner.top, inner.right, inner.bottom);
    FillRect(dc, &all, frame_brush);
    ReleaseDC(w, dc);
}

/* Called after a window of Questlog's main thread has handled a message: these are the ones on which Wine
 * draws the frame. */
static LRESULT CALLBACK after_message(int code, WPARAM wp, LPARAM lp)
{
    const CWPRETSTRUCT *m = (const CWPRETSTRUCT *)lp;
    if (code == HC_ACTION
        && (m->message == WM_NCPAINT || m->message == WM_NCACTIVATE || m->message == WM_SETTEXT
            || m->message == WM_SETICON)
        && has_frame(m->hwnd))
        paint_frame(m->hwnd);
    return CallNextHookEx(NULL, code, wp, lp);
}

/* Runs on Questlog's main thread, which creates all its windows. */
static int darken_frame(void)
{
    frame_brush = CreateSolidBrush(FRAME_COLOUR);
    return frame_brush && SetWindowsHookExW(WH_CALLWNDPROCRET, after_message, NULL, GetCurrentThreadId());
}

/* ---------------------------------------------------------------- variable fonts */

/* {98eff3a5-b667-479a-b145-e2fa5b9fdc29}, as it lies in memory */
static const BYTE font_face5_iid[16] = {0xa5, 0xf3, 0xef, 0x98, 0x67, 0xb6, 0x9a, 0x47,
                                        0xb1, 0x45, 0xe2, 0xfa, 0x5b, 0x9f, 0xdc, 0x29};

/* Make Wine's dwrite.dll answer E_NOINTERFACE when Chromium asks a font face for IDWriteFontFace5: change
 * the interface's id in dwrite's constants, in this process's memory only. dwrite itself compares and asks
 * with that same constant, so its own use of the interface goes on working. Chromium takes the refusal for
 * a Windows without variable fonts and draws them itself (DWriteVersionSupportsVariations in Blink).
 * Returns NULL when done, else why not. Runs while version.dll is being loaded, before Questlog's code. */
static const char *refuse_font_face5(void)
{
    static const char builtin[] = "Wine builtin DLL";   /* after the DOS header of each of Wine's own DLLs */
    BYTE *base = (BYTE *)LoadLibraryW(L"dwrite.dll");
    IMAGE_NT_HEADERS *nt;
    IMAGE_SECTION_HEADER *section;
    int changed = 0;

    if (!base)
        return "dwrite.dll could not be loaded";
    if (memcmp(base + sizeof(IMAGE_DOS_HEADER), builtin, sizeof builtin - 1))
        return "dwrite.dll is not Wine's own";
    nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    section = IMAGE_FIRST_SECTION(nt);
    for (int i = 0; i < nt->FileHeader.NumberOfSections; i++) {
        BYTE *start = base + section[i].VirtualAddress;
        if (memcmp(section[i].Name, ".rdata", 7))
            continue;
        for (DWORD at = 0; at + sizeof font_face5_iid <= section[i].Misc.VirtualSize; at += 4) {
            DWORD old;
            if (memcmp(start + at, font_face5_iid, sizeof font_face5_iid))
                continue;
            if (!VirtualProtect(start + at, sizeof font_face5_iid, PAGE_READWRITE, &old))
                return "dwrite.dll's constants could not be made writable";
            start[at] ^= 0xFF;
            VirtualProtect(start + at, sizeof font_face5_iid, old, &old);
            changed++;
        }
    }
    return changed ? NULL : "IDWriteFontFace5 was not found in dwrite.dll";
}

/* ---------------------------------------------------------------- Questlog's tray icon, by request */

static int set_own_tray_hidden(int hidden)
{
    struct hosts h = {{0}, 0};
    EnumWindows(own_host, (LPARAM)&h);
    for (int i = 0; i < h.count; i++) {
        NOTIFYICONDATAW data;
        memset(&data, 0, sizeof(data));
        data.cbSize = sizeof(data);
        data.hWnd = h.found[i];
        data.uID = TRAY_ICON_ID;
        data.uFlags = NIF_STATE;
        data.dwState = hidden ? NIS_HIDDEN : 0;
        data.dwStateMask = NIS_HIDDEN;
        if (notify_icon()(NIM_MODIFY, &data))
            return 1;
    }
    return 0;
}

static HANDLE tray_event(const WCHAR *what)
{
    WCHAR name[96];
    wsprintfW(name, TRAY_EVENT, GetCurrentProcessId(), what);
    return CreateEventW(NULL, FALSE, FALSE, name);
}

static DWORD WINAPI tray_thread(void *arg)
{
    HANDLE asked[2] = {tray_event(L"hide"), tray_event(L"show")};
    HANDLE done = tray_event(L"done"), failed = tray_event(L"failed");
    (void)arg;
    if (!asked[0] || !asked[1] || !done || !failed || !notify_icon()) {
        focus_log("could not create the tray-icon request events (error %lu); questlog_ctl.exe falls back to "
                  "asking Wine's tray directly", GetLastError());
        return 0;
    }
    for (;;) {
        DWORD which = WaitForMultipleObjects(2, asked, FALSE, INFINITE);
        if (which != WAIT_OBJECT_0 && which != WAIT_OBJECT_0 + 1)
            return 0;
        SetEvent(set_own_tray_hidden(which == WAIT_OBJECT_0) ? done : failed);
    }
}

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, void *reserved)
{
    int child;
    (void)reserved;
    if (reason != DLL_PROCESS_ATTACH)
        return TRUE;
    DisableThreadLibraryCalls(instance);
    if (!load_real_version()) {
        focus_log("Wine's own version.dll could not be loaded; refusing to load in its place");
        return FALSE;                      /* without the real functions Questlog must not run on ours */
    }
    if (GetEnvironmentVariableA("QUESTLOG_PROTON_BRIDGE", NULL, 0) == 0)
        return TRUE;                       /* not A2Qlinux's Questlog */
    child = strstr(GetCommandLineA(), "--type=") != NULL;
    if (!child || strstr(GetCommandLineA(), "--type=renderer")) {
        /* The pages draw in the renderers, whose output does not reach the log; the main process
         * does the same with the same dwrite.dll, so its line tells how it went in them too. */
        const char *why_not = refuse_font_face5();
        if (why_not)
            focus_log("variable fonts left to Wine, text may look thin and narrow: %s", why_not);
        else if (!child)
            focus_log("variable fonts are drawn by Questlog's own Chromium, not by Wine");
    }
    if (child)
        return TRUE;                       /* the rest is for the main process */
    if (hide_icon_on_add())
        focus_log("Questlog's tray icon is added hidden; A2Qlinux's icon stands in for it");
    else
        focus_log("Questlog.exe has no delay-loaded Shell_NotifyIconW; its tray icon shows until it is hidden");
    if (darken_frame())
        focus_log("the frame around Questlog's window is drawn dark");
    else
        focus_log("the frame around Questlog's window stays white (error %lu)", GetLastError());
    HANDLE tray = CreateThread(NULL, 0, tray_thread, NULL, 0, NULL);
    if (tray)
        CloseHandle(tray);
    if (replace_iconic()) {
        HANDLE thread = CreateThread(NULL, 0, follow_thread, NULL, 0, NULL);
        if (thread)
            CloseHandle(thread);
        focus_log("the game counts as minimized for Questlog while a window that is not Wine's is active (%s)",
                  signature);
    }
    return TRUE;
}
