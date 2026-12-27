// Short-lived, read-only Windows helper. Output is UTF-8 text, never pixels.
#include <windows.h>
#include <d3d11.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <uiautomation.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Foundation.Metadata.h>
#include <winrt/Windows.Graphics.h>
#include <winrt/Windows.Graphics.DirectX.h>
#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <winrt/Windows.Graphics.Imaging.h>
#include <winrt/Windows.Media.Ocr.h>
#include <winrt/Windows.Storage.Streams.h>
#include <cstring>
#include <iostream>
#include <string>

using namespace winrt;
using namespace winrt::Windows::Graphics;
using namespace winrt::Windows::Graphics::Capture;

static std::wstring controls(HWND hwnd) {
    com_ptr<IUIAutomation> automation;
    check_hresult(CoCreateInstance(CLSID_CUIAutomation, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_PPV_ARGS(automation.put())));
    com_ptr<IUIAutomationElement> root;
    check_hresult(automation->ElementFromHandle(hwnd, root.put()));
    com_ptr<IUIAutomationCondition> condition;
    check_hresult(automation->CreateTrueCondition(condition.put()));
    com_ptr<IUIAutomationElementArray> items;
    check_hresult(root->FindAll(TreeScope_Descendants, condition.get(), items.put()));
    int length = 0;
    check_hresult(items->get_Length(&length));
    std::wstring result;
    for (int i = 0; i < length && i < 180 && result.size() < 450; ++i) {
        com_ptr<IUIAutomationElement> item;
        if (FAILED(items->GetElement(i, item.put()))) continue;
        BOOL password = TRUE, hidden = TRUE;
        CONTROLTYPEID type = 0;
        if (FAILED(item->get_CurrentIsPassword(&password)) || password ||
            FAILED(item->get_CurrentIsOffscreen(&hidden)) || hidden ||
            FAILED(item->get_CurrentControlType(&type)) ||
            (type != UIA_ButtonControlTypeId && type != UIA_MenuItemControlTypeId &&
             type != UIA_TabItemControlTypeId)) continue;
        BSTR name = nullptr;
        if (SUCCEEDED(item->get_CurrentName(&name)) && name && *name) {
            if (!result.empty()) result += L", ";
            result += std::wstring(name).substr(0, 70);
        }
        SysFreeString(name);
    }
    return result;
}

static std::wstring read_window(HWND hwnd, bool watch) {
    if (!GraphicsCaptureSession::IsSupported()) return {};
    auto factory = get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
    GraphicsCaptureItem target{nullptr};
    check_hresult(factory->CreateForWindow(hwnd, guid_of<GraphicsCaptureItem>(), put_abi(target)));
    const auto size = target.Size();
    auto ocr = winrt::Windows::Media::Ocr::OcrEngine::TryCreateFromUserProfileLanguages();
    if (!ocr || size.Width < 1 || size.Height < 1 ||
        size.Width > 4096 || size.Height > 4096) return {};
    com_ptr<ID3D11Device> gpu;
    check_hresult(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
        gpu.put(), nullptr, nullptr));
    com_ptr<::IInspectable> inspectable;
    check_hresult(CreateDirect3D11DeviceFromDXGIDevice(gpu.as<IDXGIDevice>().get(), inspectable.put()));
    auto device = inspectable.as<winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice>();
    auto pool = Direct3D11CaptureFramePool::CreateFreeThreaded(device,
        winrt::Windows::Graphics::DirectX::DirectXPixelFormat::B8G8R8A8UIntNormalized, 2, size);
    auto session = pool.CreateCaptureSession(target);
    if (winrt::Windows::Foundation::Metadata::ApiInformation::IsPropertyPresent(
        L"Windows.Graphics.Capture.GraphicsCaptureSession", L"IsCursorCaptureEnabled"))
        session.IsCursorCaptureEnabled(false);
    session.StartCapture();
    Imaging::SoftwareBitmap latest{nullptr};
    const auto end = GetTickCount64() + (watch ? 10000 : 3300);
    std::wstring result;
    const auto capacity = static_cast<uint32_t>(size.Width * size.Height * 4);
    winrt::Windows::Storage::Streams::Buffer a(capacity), b(capacity);
    bool clean = false;
    while (GetTickCount64() < end && IsWindow(hwnd) && !IsIconic(hwnd)) {
        Sleep(clean ? 300 : (latest ? 100 : 35));
        auto frame = pool.TryGetNextFrame();
        if (frame) {
            auto newer = pool.TryGetNextFrame();
            if (newer) frame = newer;
            const auto current = frame.ContentSize();
            if (current.Width != size.Width || current.Height != size.Height) break;
            latest = Imaging::SoftwareBitmap::CreateCopyFromSurfaceAsync(frame.Surface()).get();
        }
        if (!latest || (clean && !frame)) continue;
        latest.CopyToBuffer(a);
        if (a.Length() != capacity) break;
        if (clean && b.Length() == capacity && std::memcmp(a.data(), b.data(), capacity) == 0)
            continue;
        clean = false;
        frame = nullptr;
        auto text = ocr.RecognizeAsync(latest).get();
        auto next = pool.TryGetNextFrame();
        if (next) {
            const auto changed = next.ContentSize();
            if (changed.Width != size.Width || changed.Height != size.Height) break;
            auto candidate = Imaging::SoftwareBitmap::CreateCopyFromSurfaceAsync(next.Surface()).get();
            candidate.CopyToBuffer(b);
            if (a.Length() != capacity || b.Length() != capacity ||
                std::memcmp(a.data(), b.data(), capacity) != 0) {
                latest = candidate;
                continue;
            }
        }
        auto value = std::wstring(text.Text().c_str()).substr(0, 1000);
        if (!watch) { result = value; break; }
        if (value != result) {
            result = value;
            for (auto& ch : value) if (ch == L'\r' || ch == L'\n') ch = L' ';
            std::cout << to_string(hstring(value)) << std::endl;
        }
        std::swap(a, b);
        clean = true;
        latest = nullptr;
    }
    session.Close();
    pool.Close();
    return result;
}

int wmain(int argc, wchar_t** argv) {
    try {
        if (argc != 4) return 2;
        init_apartment(apartment_type::multi_threaded);
        auto hwnd = reinterpret_cast<HWND>(std::stoull(argv[2]));
        auto pid = std::stoul(argv[3]);
        auto valid = [&]() {
            DWORD current = 0;
            return IsWindowVisible(hwnd) && !IsIconic(hwnd) &&
                GetWindowThreadProcessId(hwnd, &current) && current == pid;
        };
        if (!valid()) return 3;
        std::wstring mode(argv[1]);
        auto result = mode == L"controls" ? controls(hwnd) :
                      (mode == L"ocr" || mode == L"watch") ? read_window(hwnd, mode == L"watch") : std::wstring{};
        if (result.empty() || !valid()) return 4;
        if (mode != L"watch") std::cout << to_string(hstring(result));
        return 0;
    } catch (...) { return 5; }
}
