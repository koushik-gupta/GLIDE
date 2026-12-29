//! Microphone sound on Windows without the driver's own clean-up.
//!
//! Some laptops remove noise so hard that everything around the speech becomes digital silence and
//! words lose their first consonants. Windows lets an app ask for the sound before those effects.
use anyhow::{anyhow, ensure, Context, Result};
use std::{
    sync::{atomic::{AtomicBool, Ordering}, mpsc, Arc},
    thread::JoinHandle,
    time::Duration,
};
use windows::Win32::{
    Devices::FunctionDiscovery::PKEY_Device_FriendlyName,
    Foundation::{CloseHandle, HANDLE},
    Media::Audio::{
        eCapture, eConsole, AudioCategory_Other, AudioClientProperties, IAudioCaptureClient, IAudioClient2,
        IMMDevice, IMMDeviceEnumerator, MMDeviceEnumerator, AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED,
        AUDCLNT_STREAMFLAGS_EVENTCALLBACK, AUDCLNT_STREAMOPTIONS_RAW, DEVICE_STATE_ACTIVE,
    },
    System::{
        Com::{
            CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_ALL, COINIT_MULTITHREADED,
            STGM_READ,
        },
        Threading::{CreateEventW, WaitForSingleObject},
    },
};

const WAVE_FORMAT_IEEE_FLOAT: u16 = 3;
const WAVE_FORMAT_EXTENSIBLE: u16 = 0xFFFE;
/// 200 ms, in units of 100 ns.
const BUFFER: i64 = 2_000_000;

/// Records until it is dropped.
pub struct RawMic {
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
    pub sample_rate: u32,
    pub channels: usize,
}

impl RawMic {
    /// Opens the microphone called `name` and hands its interleaved samples to the function that
    /// `on_format` returns. Fails when the driver has no unprocessed sound.
    pub fn open<F>(name: &str, on_format: impl FnOnce(u32, usize) -> F + Send + 'static) -> Result<Self>
    where
        F: FnMut(&[f32]) + 'static,
    {
        let stop = Arc::new(AtomicBool::new(false));
        let (ready, opened) = mpsc::channel();
        let (name, stopped) = (name.to_owned(), Arc::clone(&stop));
        let thread = std::thread::Builder::new().name("raw-mic".into()).spawn(move || {
            // SAFETY: this thread owns every COM object it makes and drops them before uninitializing.
            unsafe {
                if let Err(e) = CoInitializeEx(None, COINIT_MULTITHREADED).ok() {
                    let _ = ready.send(Err(anyhow!(e)));
                    return;
                }
                match Capture::start(&name) {
                    Ok(capture) => {
                        let _ = ready.send(Ok((capture.sample_rate, capture.channels)));
                        let mut on_audio = on_format(capture.sample_rate, capture.channels);
                        if let Err(e) = capture.run(&stopped, &mut on_audio) {
                            tracing::warn!("Unprocessed microphone stopped: {e:#}");
                        }
                    }
                    Err(e) => {
                        let _ = ready.send(Err(e));
                    }
                }
                CoUninitialize();
            }
        })?;
        let (sample_rate, channels) = opened.recv().context("the microphone thread ended")??;
        Ok(Self { stop, thread: Some(thread), sample_rate, channels })
    }
}

impl Drop for RawMic {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

struct Event(HANDLE);

impl Drop for Event {
    fn drop(&mut self) {
        // SAFETY: the handle came from CreateEventW and is closed once.
        let _ = unsafe { CloseHandle(self.0) };
    }
}

struct Capture {
    client: IAudioClient2,
    packets: IAudioCaptureClient,
    filled: Event,
    sample_rate: u32,
    channels: usize,
}

impl Capture {
    unsafe fn start(name: &str) -> Result<Self> { unsafe {
        let client: IAudioClient2 = find(name)?.Activate(CLSCTX_ALL, None)?;
        client
            .SetClientProperties(&AudioClientProperties {
                cbSize: size_of::<AudioClientProperties>() as u32,
                bIsOffload: false.into(),
                eCategory: AudioCategory_Other,
                Options: AUDCLNT_STREAMOPTIONS_RAW,
            })
            .context("no unprocessed sound from this microphone")?;
        let format = client.GetMixFormat()?;
        let (tag, bits, sample_rate, channels) =
            ((*format).wFormatTag, (*format).wBitsPerSample, (*format).nSamplesPerSec, usize::from((*format).nChannels));
        let started = client.Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, BUFFER, 0, format, None);
        CoTaskMemFree(Some(format.cast_const().cast()));
        started?;
        // Windows mixes shared sound as 32-bit float.
        ensure!(bits == 32 && channels > 0 && [WAVE_FORMAT_IEEE_FLOAT, WAVE_FORMAT_EXTENSIBLE].contains(&tag),
            "unexpected microphone format {tag} with {bits} bits");
        let filled = Event(CreateEventW(None, false, false, None)?);
        client.SetEventHandle(filled.0)?;
        let packets = client.GetService()?;
        client.Start()?;
        Ok(Self { client, packets, filled, sample_rate, channels })
    }}

    unsafe fn run(&self, stop: &AtomicBool, on_audio: &mut impl FnMut(&[f32])) -> Result<()> { unsafe {
        let mut silence = Vec::new();
        while !stop.load(Ordering::Acquire) {
            WaitForSingleObject(self.filled.0, Duration::from_millis(200).as_millis() as u32);
            while self.packets.GetNextPacketSize()? > 0 {
                let (mut data, mut frames, mut flags) = (std::ptr::null_mut(), 0, 0);
                self.packets.GetBuffer(&mut data, &mut frames, &mut flags, None, None)?;
                let len = frames as usize * self.channels;
                if flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0 || data.is_null() {
                    silence.resize(len, 0.0);
                    on_audio(&silence[..len]);
                } else {
                    on_audio(std::slice::from_raw_parts(data.cast::<f32>(), len));
                }
                self.packets.ReleaseBuffer(frames)?;
            }
        }
        self.client.Stop()?;
        Ok(())
    }}
}

/// The microphone with this name. The default one is tried first because names can repeat.
unsafe fn find(name: &str) -> Result<IMMDevice> { unsafe {
    let all: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
    let called = |device: &IMMDevice| -> Result<bool> {
        Ok(device.OpenPropertyStore(STGM_READ)?.GetValue(&PKEY_Device_FriendlyName)?.to_string() == name)
    };
    if let Ok(device) = all.GetDefaultAudioEndpoint(eCapture, eConsole) {
        if called(&device)? {
            return Ok(device);
        }
    }
    let devices = all.EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE)?;
    for i in 0..devices.GetCount()? {
        let device = devices.Item(i)?;
        if called(&device)? {
            return Ok(device);
        }
    }
    Err(anyhow!("microphone {name:?} not found"))
}}

#[test]
fn an_unknown_microphone_is_an_error() {
    let opened = RawMic::open("no such microphone 7d1f", |_, _| |_: &[f32]| {});
    assert!(opened.is_err());
}
