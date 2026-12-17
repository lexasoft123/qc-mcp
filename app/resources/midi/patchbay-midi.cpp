// Build against Windows.Devices.Midi2 metadata only. The system supplies WinRT.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Devices.Midi2.h>
#include <winrt/Windows.Devices.Midi2.Transports.Loopback.h>
#include <cstdio>
#include <string_view>

namespace midi = winrt::Windows::Devices::Midi2;
namespace loopback = midi::Transports::Loopback;

struct Pair {
    const wchar_t* publicName;
    const wchar_t* linkName;
    const wchar_t* id;
};

constexpr Pair input{L"Patchbay In", L"Patchbay In Link", L"PBQCDAWIN"};
constexpr Pair output{L"Patchbay Out", L"Patchbay Out Link", L"PBQCDAWOUT"};

constexpr const Pair* route(std::wstring_view argument) {
    if (argument == L"dawIn") return &input;
    if (argument == L"dawOut") return &output;
    return nullptr;
}

static_assert(route(L"dawIn") == &input && route(L"dawOut") == &output);
static_assert(!route(L"qcIn") && !route(L"") && !route(L"dawIn Link"));

enum Result { ok = 0, invalid = 2, unavailable = 3, creationFailed = 4 };

int wmain(int argc, wchar_t** argv) {
    if (argc != 2) return invalid;
    const auto* pair = route(argv[1]);
    if (!pair && std::wstring_view(argv[1]) != L"--check") return invalid;

    // Never load app-local copies of the preview runtime, including from cwd.
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)) return unavailable;
    Result failure = unavailable;
    try {
        winrt::init_apartment();
        auto api = winrt::try_get_activation_factory<midi::MidiApi, midi::IMidiApiStatics>();
        auto manager = winrt::try_get_activation_factory<
            loopback::MidiLoopbackManager, loopback::IMidiLoopbackManagerStatics>();
        if (!api || !manager) return unavailable;
        if (!pair) return ok; // Read-only API probe, no service start or port creation.
        if (!api.EnsureServiceAvailable() || !manager.IsTransportAvailable()) return unavailable;

        // A and B have separate ID namespaces. Match the console fallback's
        // stable identifier on both ends so the two providers cannot race
        // to create an extra pair under different IDs.
        loopback::MidiLoopbackEndpointDefinition a(pair->publicName, L"Patchbay DAW", pair->id);
        loopback::MidiLoopbackEndpointDefinition b(pair->linkName, L"Patchbay monitor", pair->id);
        a.CreateOnlyUmpEndpoint(false);
        b.CreateOnlyUmpEndpoint(false);
        failure = creationFailed;
        auto response = manager.CreateTransientLoopback(loopback::MidiLoopbackCreationConfig(a, b));
        // The service owns the pair until it stops. Never persist configuration
        // or remove a pair, including one created by an earlier Patchbay process.
        return response && response.Success() ? ok : creationFailed;
    } catch (const winrt::hresult_error& error) {
        std::fwprintf(stderr, L"MIDI Services: %ls\n", error.message().c_str());
        return failure;
    }
}
