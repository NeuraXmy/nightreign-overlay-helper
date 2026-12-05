#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <audioclient.h>
#include <audioclientactivationparams.h>
#include <mmdeviceapi.h>
#include <tlhelp32.h>
#include <wrl.h>
#include <wrl/implements.h>
#include <cstdio>
#include <fcntl.h>
#include <io.h>
#include <memory>
#include <vector>

using Microsoft::WRL::ComPtr;
using Microsoft::WRL::FtmBase;
using Microsoft::WRL::Make;
using Microsoft::WRL::RuntimeClass;
using Microsoft::WRL::RuntimeClassFlags;
using Microsoft::WRL::ClassicCom;

namespace {
constexpr DWORD SampleRate = 48000;
constexpr WORD Channels = 2;

struct CloseHandleDeleter {
    void operator()(void* handle) const { CloseHandle(handle); }
};
using Handle = std::unique_ptr<void, CloseHandleDeleter>;

class Activation final
    : public RuntimeClass<RuntimeClassFlags<ClassicCom>, IActivateAudioInterfaceCompletionHandler, FtmBase> {
public:
    HRESULT RuntimeClassInitialize(DWORD pid) {
        ready_.reset(CreateEventW(nullptr, TRUE, FALSE, nullptr));
        if (!ready_) return HRESULT_FROM_WIN32(GetLastError());
        params_.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK;
        params_.ProcessLoopbackParams.TargetProcessId = pid;
        params_.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE;
        blob_.vt = VT_BLOB;
        blob_.blob.cbSize = sizeof(params_);
        blob_.blob.pBlobData = reinterpret_cast<BYTE*>(&params_);
        return S_OK;
    }

    STDMETHODIMP ActivateCompleted(IActivateAudioInterfaceAsyncOperation* operation) override {
        ComPtr<IUnknown> result;
        HRESULT activation = E_FAIL;
        status_ = operation->GetActivateResult(&activation, &result);
        if (SUCCEEDED(status_)) status_ = activation;
        if (SUCCEEDED(status_)) status_ = result.As(&client_);
        SetEvent(ready_.get());
        return S_OK;
    }

    HRESULT Open(ComPtr<IAudioClient>& client) {
        ComPtr<IActivateAudioInterfaceAsyncOperation> operation;
        HRESULT hr = ActivateAudioInterfaceAsync(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, __uuidof(IAudioClient),
                                                 &blob_, this, &operation);
        if (FAILED(hr)) return hr;
        if (WaitForSingleObject(ready_.get(), 5000) != WAIT_OBJECT_0) return HRESULT_FROM_WIN32(ERROR_TIMEOUT);
        client = client_;
        return status_;
    }

private:
    Handle ready_;
    AUDIOCLIENT_ACTIVATION_PARAMS params_{};
    PROPVARIANT blob_{};
    HRESULT status_ = E_FAIL;
    ComPtr<IAudioClient> client_;
};

Handle FindProcess(const wchar_t* name, DWORD& pid) {
    HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) return {};
    Handle guard(snapshot);
    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (!Process32FirstW(snapshot, &entry)) return {};
    do {
        if (_wcsicmp(entry.szExeFile, name) != 0) continue;
        Handle process(OpenProcess(SYNCHRONIZE, FALSE, entry.th32ProcessID));
        if (process && WaitForSingleObject(process.get(), 0) == WAIT_TIMEOUT) {
            pid = entry.th32ProcessID;
            return process;
        }
    } while (Process32NextW(snapshot, &entry));
    return {};
}

HRESULT DefaultEndpoint(IMMDeviceEnumerator* devices, ComPtr<IMMDevice>& device) {
    return devices->GetDefaultAudioEndpoint(eRender, eConsole, &device);
}

bool IsSameDefaultEndpoint(IMMDeviceEnumerator* devices, IMMDevice* active) {
    ComPtr<IMMDevice> current;
    if (FAILED(DefaultEndpoint(devices, current))) return false;
    LPWSTR old_id = nullptr, new_id = nullptr;
    const bool same = SUCCEEDED(active->GetId(&old_id)) && SUCCEEDED(current->GetId(&new_id))
                   && wcscmp(old_id, new_id) == 0;
    CoTaskMemFree(old_id);
    CoTaskMemFree(new_id);
    return same;
}

int Failure(const char* operation, HRESULT hr) {
    std::fprintf(stderr, "%s: 0x%08lx\n", operation, static_cast<unsigned long>(hr));
    return 1;
}

int Capture(HANDLE parent, bool by_process, const wchar_t* target) {
    ComPtr<IAudioClient> client;
    Handle process;
    ComPtr<IMMDeviceEnumerator> devices;
    ComPtr<IMMDevice> endpoint;
    HRESULT hr;
    if (by_process) {
        DWORD pid = 0;
        while (!(process = FindProcess(target, pid))) {
            if (WaitForSingleObject(parent, 1000) != WAIT_TIMEOUT) return 0;
        }
        auto activation = Make<Activation>();
        if (!activation) return Failure("activation allocation", E_OUTOFMEMORY);
        hr = activation->RuntimeClassInitialize(pid);
        if (SUCCEEDED(hr)) hr = activation->Open(client);
    } else {
        hr = CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&devices));
        if (SUCCEEDED(hr)) hr = target ? devices->GetDevice(target, &endpoint)
                                      : DefaultEndpoint(devices.Get(), endpoint);
        if (SUCCEEDED(hr)) hr = endpoint->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &client);
    }
    if (FAILED(hr)) return Failure("WASAPI activation", hr);

    WAVEFORMATEX format{WAVE_FORMAT_IEEE_FLOAT, Channels, SampleRate, SampleRate * Channels * sizeof(float),
                        Channels * sizeof(float), 32, 0};
    const DWORD stream_flags = AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
                             | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY | AUDCLNT_STREAMFLAGS_EVENTCALLBACK;
    hr = client->Initialize(AUDCLNT_SHAREMODE_SHARED, stream_flags, 10000000, 0, &format, nullptr);
    if (FAILED(hr)) return Failure("WASAPI initialize", hr);
    Handle frame_ready(CreateEventW(nullptr, FALSE, FALSE, nullptr));
    if (!frame_ready) return Failure("WASAPI event", HRESULT_FROM_WIN32(GetLastError()));
    hr = client->SetEventHandle(frame_ready.get());
    if (FAILED(hr)) return Failure("WASAPI event", hr);
    ComPtr<IAudioCaptureClient> capture;
    hr = client->GetService(IID_PPV_ARGS(&capture));
    if (FAILED(hr)) return Failure("WASAPI capture service", hr);
    hr = client->Start();
    if (FAILED(hr)) return Failure("WASAPI start", hr);

    std::fprintf(stderr, "ready\n");
    std::vector<float> silence;
    ULONGLONG last_check = GetTickCount64();
    ULONGLONG last_flush = last_check;
    const HANDLE events[] = {parent, frame_ready.get()};
    while (true) {
        const DWORD wait = WaitForMultipleObjects(2, events, FALSE, 80);
        if (wait == WAIT_OBJECT_0) return 0;
        if (wait == WAIT_FAILED) return Failure("WASAPI wait", HRESULT_FROM_WIN32(GetLastError()));
        const auto now = GetTickCount64();
        if (now - last_check >= 1000) {
            last_check = now;
            if (process && WaitForSingleObject(process.get(), 0) != WAIT_TIMEOUT) return 2;
            if (!by_process && !target && !IsSameDefaultEndpoint(devices.Get(), endpoint.Get())) return 2;
        }
        UINT32 pending = 0;
        while (SUCCEEDED(hr = capture->GetNextPacketSize(&pending)) && pending > 0) {
            BYTE* data = nullptr;
            UINT32 frames = 0;
            DWORD flags = 0;
            UINT64 time = 0;
            hr = capture->GetBuffer(&data, &frames, &flags, nullptr, &time);
            if (hr == AUDCLNT_S_BUFFER_EMPTY) break;
            if (FAILED(hr)) return Failure("WASAPI read", hr);
            if (flags & AUDCLNT_BUFFERFLAGS_SILENT) {
                silence.assign(static_cast<size_t>(frames) * Channels, 0);
                data = reinterpret_cast<BYTE*>(silence.data());
            }
            // Binary packet: QPC timestamp in 100 ns units, frame count, WASAPI flags, then interleaved float PCM.
            bool written = std::fwrite(&time, sizeof(time), 1, stdout) == 1
                        && std::fwrite(&frames, sizeof(frames), 1, stdout) == 1
                        && std::fwrite(&flags, sizeof(flags), 1, stdout) == 1
                        && std::fwrite(data, format.nBlockAlign, frames, stdout) == frames;
            hr = capture->ReleaseBuffer(frames);
            if (!written) return 0;
            if (FAILED(hr)) return Failure("WASAPI release", hr);
        }
        if (FAILED(hr)) return Failure("WASAPI packet", hr);
        if (now - last_flush >= 80) {
            if (std::fflush(stdout) != 0) return 0;
            last_flush = now;
        }
    }
}
} // namespace

int wmain(int argc, wchar_t** argv) {
    if (argc < 3 || argc > 4) return 64;
    const bool by_process = argc == 4 && wcscmp(argv[2], L"--process") == 0;
    if (!by_process && wcscmp(argv[2], L"--endpoint") != 0) return 64;
    Handle parent(OpenProcess(SYNCHRONIZE, FALSE, wcstoul(argv[1], nullptr, 10)));
    if (!parent) return 64;
    if (_setmode(_fileno(stdout), _O_BINARY) < 0) return 1;
    static char output_buffer[64 * 1024];
    if (setvbuf(stdout, output_buffer, _IOFBF, sizeof(output_buffer)) != 0) return 1;
    HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (FAILED(hr)) return Failure("COM initialization", hr);
    const int result = Capture(parent.get(), by_process, argc == 4 ? argv[3] : nullptr);
    CoUninitialize();
    return result;
}
