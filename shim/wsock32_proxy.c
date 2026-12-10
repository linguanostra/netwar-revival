/*
 * wsock32_proxy.c
 *
 * Lightweight zero-sudo 32-bit WSOCK32.DLL proxy for netWAR Revival.
 * Preserves all WinSock 1.1 ordinal exports by forwarding to ws2_32.dll,
 * while redirecting legacy Headland Digital Media hostnames to NETWAR_SERVER_IP.
 */

#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <ctype.h>
#include <stdio.h>
#include <string.h>

typedef struct hostent* (WSAAPI *fn_gethostbyname)(const char* name);
typedef HANDLE (WSAAPI *fn_WSAAsyncGetHostByName)(
    HWND hWnd, unsigned int wMsg, const char* name, char* buf, int buflen);

static HMODULE g_ws2_32 = NULL;
static fn_gethostbyname g_real_gethostbyname = NULL;
static fn_WSAAsyncGetHostByName g_real_WSAAsyncGetHostByName = NULL;

static int strcasecmp_ascii(const char* a, const char* b) {
    if (!a || !b) return -1;
    while (*a && *b) {
        int ca = tolower((unsigned char)*a);
        int cb = tolower((unsigned char)*b);
        if (ca != cb) return ca - cb;
        a++;
        b++;
    }
    return (unsigned char)*a - (unsigned char)*b;
}

static void ensure_ws2_32(void) {
    if (!g_ws2_32) {
        g_ws2_32 = LoadLibraryA("ws2_32.dll");
        if (g_ws2_32) {
            g_real_gethostbyname =
                (fn_gethostbyname)(void*)GetProcAddress(g_ws2_32, "gethostbyname");
            g_real_WSAAsyncGetHostByName =
                (fn_WSAAsyncGetHostByName)(void*)GetProcAddress(g_ws2_32, "WSAAsyncGetHostByName");
        }
    }
}

static int is_netwar_host(const char* name) {
    if (!name) return 0;
    return strcasecmp_ascii(name, "mw.oln.headland-media.com") == 0 ||
           strcasecmp_ascii(name, "chat.net-wars.com") == 0;
}

static unsigned long resolve_redirect_ipv4(void) {
    char ipbuf[64] = {0};
    DWORD n = GetEnvironmentVariableA("NETWAR_SERVER_IP", ipbuf, sizeof(ipbuf));
    if (n == 0 || n >= sizeof(ipbuf)) {
        FILE* f = fopen("netwar_server.ini", "r");
        if (f) {
            if (fgets(ipbuf, sizeof(ipbuf), f)) {
                size_t len = strlen(ipbuf);
                while (len > 0 && (ipbuf[len - 1] == '\r' || ipbuf[len - 1] == '\n' ||
                                   ipbuf[len - 1] == ' ' || ipbuf[len - 1] == '\t')) {
                    ipbuf[--len] = '\0';
                }
            }
            fclose(f);
        }
    }
    if (!ipbuf[0]) {
        strcpy(ipbuf, "127.0.0.1");
    }
    unsigned long addr = inet_addr(ipbuf);
    if (addr == INADDR_NONE) {
        addr = inet_addr("127.0.0.1");
    }
    return addr;
}

/* Thread-local storage is simplest via static buffer per call on Win95-era single-thread DNS */
static struct hostent g_he;
static char g_hostname_buf[128];
static char* g_aliases[1] = {NULL};
static unsigned long g_addr_val = 0;
static char* g_addr_list[2] = {NULL, NULL};

struct hostent* WSAAPI proxy_gethostbyname(const char* name) {
    if (is_netwar_host(name)) {
        g_addr_val = resolve_redirect_ipv4();
        strncpy(g_hostname_buf, name, sizeof(g_hostname_buf) - 1);
        g_hostname_buf[sizeof(g_hostname_buf) - 1] = '\0';
        g_addr_list[0] = (char*)&g_addr_val;
        g_addr_list[1] = NULL;
        g_he.h_name = g_hostname_buf;
        g_he.h_aliases = g_aliases;
        g_he.h_addrtype = AF_INET;
        g_he.h_length = 4;
        g_he.h_addr_list = g_addr_list;
        return &g_he;
    }
    ensure_ws2_32();
    if (g_real_gethostbyname) {
        return g_real_gethostbyname(name);
    }
    return NULL;
}

HANDLE WSAAPI proxy_WSAAsyncGetHostByName(
    HWND hWnd, unsigned int wMsg, const char* name, char* buf, int buflen) {
    if (is_netwar_host(name)) {
        if (!buf || buflen < (int)(sizeof(struct hostent) + 32 + strlen(name) + 1)) {
            SetLastError(WSAENOBUFS);
            PostMessageA(hWnd, wMsg, (WPARAM)1, MAKELPARAM(0, WSAENOBUFS));
            return (HANDLE)1;
        }
        unsigned long ip = resolve_redirect_ipv4();
        struct hostent* he = (struct hostent*)buf;
        char* p = buf + sizeof(struct hostent);
        char** aliases = (char**)p;
        aliases[0] = NULL;
        p += sizeof(char*);

        char** addr_list = (char**)p;
        p += sizeof(char*) * 2;

        unsigned long* addr_slot = (unsigned long*)p;
        *addr_slot = ip;
        p += sizeof(unsigned long);

        size_t namelen = strlen(name) + 1;
        memcpy(p, name, namelen);

        he->h_name = p;
        he->h_aliases = aliases;
        he->h_addrtype = AF_INET;
        he->h_length = 4;
        he->h_addr_list = addr_list;
        addr_list[0] = (char*)addr_slot;
        addr_list[1] = NULL;

        int used = (int)((p + namelen) - buf);
        PostMessageA(hWnd, wMsg, (WPARAM)1, MAKELPARAM(used, 0));
        return (HANDLE)1;
    }
    ensure_ws2_32();
    if (g_real_WSAAsyncGetHostByName) {
        return g_real_WSAAsyncGetHostByName(hWnd, wMsg, name, buf, buflen);
    }
    return NULL;
}

static HANDLE g_chrome_thread = NULL;
static volatile LONG g_chrome_stop = 0;

static const char* kOrigWndProcProp = "NW_ORIG_WNDPROC";

static LRESULT CALLBACK gameplay_wndproc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    WNDPROC orig = (WNDPROC)GetPropA(hwnd, kOrigWndProcProp);
    if (msg == WM_KEYDOWN || msg == WM_KEYUP || msg == WM_SYSKEYDOWN || msg == WM_SYSKEYUP) {
        if (wParam == VK_SPACE || wParam == VK_LWIN || wParam == VK_RWIN) {
            wParam = VK_CONTROL;
            if (msg == WM_SYSKEYDOWN) msg = WM_KEYDOWN;
            if (msg == WM_SYSKEYUP) msg = WM_KEYUP;
        }
    } else if (msg == WM_NCDESTROY) {
        RemovePropA(hwnd, kOrigWndProcProp);
        if (orig) {
            SetWindowLongA(hwnd, GWL_WNDPROC, (LONG)(LONG_PTR)orig);
        }
    }
    if (orig) {
        return CallWindowProcA(orig, hwnd, msg, wParam, lParam);
    }
    return DefWindowProcA(hwnd, msg, wParam, lParam);
}

static BOOL CALLBACK enum_netwar_windows(HWND hwnd, LPARAM lParam) {
    DWORD pid = 0;
    (void)lParam;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid != GetCurrentProcessId() || !IsWindowVisible(hwnd)) {
        return TRUE;
    }

    RECT cr = {0, 0, 0, 0};
    if (!GetClientRect(hwnd, &cr)) {
        return TRUE;
    }
    int cw = cr.right - cr.left;
    int ch = cr.bottom - cr.top;
    if (cw < 600 || ch < 440) {
        return TRUE;
    }

    char cls[64] = {0};
    GetClassNameA(hwnd, cls, sizeof(cls));
    if (strcmp(cls, "#32770") != 0) {
        /* Subclass Netwar.dll gameplay window so Space / Command (⌘) act as Fire (VK_CONTROL),
           avoiding macOS Mission Control on Ctrl + Up Arrow. */
        if (!GetPropA(hwnd, kOrigWndProcProp)) {
            LONG_PTR prev = SetWindowLongA(hwnd, GWL_WNDPROC, (LONG)(LONG_PTR)gameplay_wndproc);
            if (prev) {
                SetPropA(hwnd, kOrigWndProcProp, (HANDLE)prev);
            }
        }
        return TRUE;
    }

    LONG style = GetWindowLongA(hwnd, GWL_STYLE);
    if ((style & WS_CAPTION) == WS_CAPTION) {
        return TRUE;
    }

    LONG ex_style = GetWindowLongA(hwnd, GWL_EXSTYLE);
    LONG new_style = (style & ~(LONG)WS_POPUP) | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;

    RECT adj = {0, 0, cw, ch};
    AdjustWindowRectEx(&adj, (DWORD)new_style, FALSE, (DWORD)ex_style);

    RECT wr = {0, 0, 0, 0};
    GetWindowRect(hwnd, &wr);
    int x = wr.left < 40 ? 80 : wr.left;
    int y = wr.top < 40 ? 60 : wr.top;

    char title[64] = {0};
    if (GetWindowTextA(hwnd, title, sizeof(title)) == 0) {
        SetWindowTextA(hwnd, "netWAR");
    }
    SetWindowLongA(hwnd, GWL_STYLE, new_style);
    SetWindowPos(
        hwnd, NULL, x, y,
        adj.right - adj.left, adj.bottom - adj.top,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
    );
    return TRUE;
}

static DWORD WINAPI window_chrome_worker(LPVOID arg) {
    (void)arg;
    while (!InterlockedCompareExchange(&g_chrome_stop, 0, 0)) {
        EnumWindows(enum_netwar_windows, 0);
        Sleep(150);
    }
    return 0;
}

static int is_netwarapp_process(void) {
    char mod[MAX_PATH] = {0};
    DWORD n = GetModuleFileNameA(NULL, mod, sizeof(mod));
    if (n == 0 || n >= sizeof(mod)) return 0;
    const char* base = strrchr(mod, '\\');
    base = base ? (base + 1) : mod;
    return strcasecmp_ascii(base, "NetWarApp.exe") == 0;
}

BOOL WINAPI DllMain(HINSTANCE hinstDLL, DWORD fdwReason, LPVOID lpvReserved) {
    (void)hinstDLL;
    (void)lpvReserved;
    if (fdwReason == DLL_PROCESS_ATTACH) {
        if (is_netwarapp_process()) {
            g_chrome_stop = 0;
            g_chrome_thread = CreateThread(NULL, 0, window_chrome_worker, NULL, 0, NULL);
        }
    } else if (fdwReason == DLL_PROCESS_DETACH) {
        if (g_chrome_thread) {
            InterlockedExchange(&g_chrome_stop, 1);
            WaitForSingleObject(g_chrome_thread, 500);
            CloseHandle(g_chrome_thread);
            g_chrome_thread = NULL;
        }
        if (g_ws2_32) {
            FreeLibrary(g_ws2_32);
            g_ws2_32 = NULL;
        }
    }
    return TRUE;
}
