// A compositor-only surface immediately below the Qt tool window. No desktop
// pixels are read by the application. The Qt window keeps its per-pixel alpha.
#include <windows.h>
#include <dwmapi.h>
#include <DispatcherQueue.h>
#include <windows.ui.composition.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Foundation.Numerics.h>
#include <winrt/Windows.System.h>
#include <winrt/Windows.UI.Composition.h>
#include <winrt/Windows.UI.Composition.Desktop.h>
#include <memory>

namespace {
namespace comp = winrt::Windows::UI::Composition;
namespace sys = winrt::Windows::System;
namespace interop = ABI::Windows::UI::Composition::Desktop;

struct Glass {
    HWND host = nullptr;
    sys::DispatcherQueueController queue{nullptr};
    comp::Compositor compositor{nullptr};
    comp::Desktop::DesktopWindowTarget target{nullptr};
    comp::CompositionRoundedRectangleGeometry bounds{nullptr};
    comp::SpriteVisual surface{nullptr};

    void init() {
        // Qt owns the GUI thread's COM apartment and message pump.
        if (!sys::DispatcherQueue::GetForCurrentThread()) {
            DispatcherQueueOptions options{sizeof(DispatcherQueueOptions),
                                           DQTYPE_THREAD_CURRENT, DQTAT_COM_NONE};
            winrt::check_hresult(CreateDispatcherQueueController(options,
                reinterpret_cast<ABI::Windows::System::IDispatcherQueueController**>(
                    winrt::put_abi(queue))));
        }
        compositor = comp::Compositor();
        host = CreateWindowExW(WS_EX_NOREDIRECTIONBITMAP | WS_EX_NOACTIVATE |
                               WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT,
                               L"STATIC", L"", WS_POPUP | WS_DISABLED,
                               0, 0, 1, 1, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
        if (!host) winrt::throw_last_error();
        const BOOL on = TRUE;
        constexpr DWORD useHostBackdropBrush = 17;
        winrt::check_hresult(DwmSetWindowAttribute(host, useHostBackdropBrush, &on, sizeof(on)));
        auto desktop = compositor.as<interop::ICompositorDesktopInterop>();
        winrt::check_hresult(desktop->CreateDesktopWindowTarget(host, false,
            reinterpret_cast<interop::IDesktopWindowTarget**>(winrt::put_abi(target))));
        bounds = compositor.CreateRoundedRectangleGeometry();
        surface = compositor.CreateSpriteVisual();
        surface.Clip(compositor.CreateGeometricClip(bounds));
        surface.Brush(compositor.CreateHostBackdropBrush());
        // Mix in fine detail from the actual desktop beneath the frosted layer.
        surface.Opacity(0.78f);
        target.Root(surface);
    }

    ~Glass() {
        if (host) DestroyWindow(host);
    }
};
}

extern "C" __declspec(dllexport) void* __cdecl glide_create() noexcept {
    try {
        auto glass = std::make_unique<Glass>();
        glass->init();
        return glass.release();
    } catch (...) {
        return nullptr;
    }
}

extern "C" __declspec(dllexport) int __cdecl glide_place(
        void* handle, HWND front, int left, int top, int width, int height, float radius) noexcept {
    auto* glass = static_cast<Glass*>(handle);
    if (!glass) return 0;
    if (!front) {
        ShowWindow(glass->host, SW_HIDE);
        return 1;
    }
    RECT rect{};
    if (width < 1 || height < 1 || !GetWindowRect(front, &rect)) return 0;
    try {
        const winrt::Windows::Foundation::Numerics::float2 size{
            static_cast<float>(width), static_cast<float>(height)};
        glass->bounds.Size(size);
        glass->bounds.CornerRadius({radius, radius});
        glass->surface.Size(size);
        return SetWindowPos(glass->host, front, rect.left+left, rect.top+top, width, height,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER);
    } catch (...) {
        return 0;
    }
}

extern "C" __declspec(dllexport) void __cdecl glide_destroy(void* handle) noexcept {
    delete static_cast<Glass*>(handle);
}
