// Native Messaging transports a uint32 length followed by UTF-8 JSON.
// No command interpretation, network sockets, shell or browser data on disk.
#include <windows.h>
#include <array>
#include <string>

static bool forward(HANDLE from, HANDLE to) {
    DWORD available = 0, read = 0, written = 0;
    if (!PeekNamedPipe(from, nullptr, 0, nullptr, &available, nullptr)) return false;
    if (!available) return true;
    std::array<char,4096> bytes;
    return ReadFile(from, bytes.data(), static_cast<DWORD>(bytes.size()), &read, nullptr)
        && read && WriteFile(to, bytes.data(), read, &written, nullptr) && read == written;
}

int wmain(int argc, wchar_t** argv) {
    if (argc < 2 || std::wstring(argv[1]).find(L"chrome-extension://") != 0) return 1;
    wchar_t name[128]{};
    DWORD size = sizeof(name);
    if (RegGetValueW(HKEY_CURRENT_USER, L"Software\\GLIDE", L"BrowserSession",
                     RRF_RT_REG_SZ, nullptr, name, &size) != ERROR_SUCCESS) return 2;
    std::wstring id(name);
    if (id.size() != 32 || id.find_first_not_of(L"0123456789abcdef") != std::wstring::npos) return 3;
    const auto endpoint = LR"(\\.\pipe\glide-browser-)" + id;
    auto pipe = CreateFileW(endpoint.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                            OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr);
    if (pipe == INVALID_HANDLE_VALUE) return 4;
    while (forward(pipe, GetStdHandle(STD_OUTPUT_HANDLE)) &&
           forward(GetStdHandle(STD_INPUT_HANDLE), pipe)) Sleep(12);
    CloseHandle(pipe);
    return 0;
}
