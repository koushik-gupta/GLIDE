//! Bounded 16 kHz mono speech stream. The audio callback never waits for Piper.
use crate::SpeechFeedbackGuard;
use anyhow::{anyhow, bail, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use std::sync::mpsc;
use std::time::Duration;
use tokio::sync::mpsc::{error::TryRecvError, Receiver};

struct Samples {
    incoming: Receiver<Vec<i16>>,
    block: std::vec::IntoIter<i16>,
    phase: u64,
    left: f32,
    right: f32,
}

impl Samples {
    fn new(incoming: Receiver<Vec<i16>>, rate: u32) -> Self {
        Self {
            incoming,
            block: Vec::new().into_iter(),
            phase: u64::from(rate),
            left: 0.,
            right: 0.,
        }
    }

    fn next(&mut self, rate: u32) -> Result<f32, TryRecvError> {
        let rate = u64::from(rate);
        while self.phase >= rate {
            while self.block.len() == 0 {
                self.block = self.incoming.try_recv()?.into_iter();
            }
            self.left = self.right;
            self.right = f32::from(self.block.next().unwrap()) / 32768.;
            self.phase -= rate;
        }
        let sample = self.left + (self.right - self.left) * self.phase as f32 / rate as f32;
        self.phase += 16_000;
        Ok(sample)
    }
}

pub fn play_speech(incoming: Receiver<Vec<i16>>, guard: SpeechFeedbackGuard) -> Result<()> {
    let device = cpal::default_host()
        .default_output_device()
        .ok_or_else(|| anyhow!("No audio output device"))?;
    let config = device.default_output_config()?;
    match config.sample_format() {
        cpal::SampleFormat::F32 => play::<f32>(device, config.into(), incoming, guard),
        cpal::SampleFormat::I16 => play::<i16>(device, config.into(), incoming, guard),
        cpal::SampleFormat::U16 => play::<u16>(device, config.into(), incoming, guard),
        format => bail!("Unsupported audio output: {format}"),
    }
}

fn play<T: cpal::SizedSample + cpal::FromSample<f32>>(
    device: cpal::Device,
    config: cpal::StreamConfig,
    incoming: Receiver<Vec<i16>>,
    guard: SpeechFeedbackGuard,
) -> Result<()> {
    let channels = config.channels as usize;
    let rate = config.sample_rate.0;
    let mut samples = Samples::new(incoming, rate);
    let (done, rx) = mpsc::sync_channel(1);
    let failed = done.clone();
    let mut ended = false;
    let stream = device.build_output_stream(
        &config,
        move |data: &mut [T], _| {
            data.fill(T::from_sample(0.));
            if ended {
                return;
            }
            for frame in data.chunks_mut(channels) {
                match samples.next(rate) {
                    Ok(sample) => frame.fill(T::from_sample(sample)),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => {
                        ended = true;
                        let _ = done.try_send(Ok(()));
                        break;
                    }
                }
            }
        },
        move |e| {
            let _ = failed.try_send(Err(anyhow!(e)));
        },
        None,
    )?;
    stream.play()?;
    while guard.is_speaking() {
        match rx.recv_timeout(Duration::from_millis(15)) {
            Ok(result) => {
                result?;
                // Let the final hardware buffer drain.
                std::thread::sleep(Duration::from_millis(75));
                break;
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(_) => bail!("Speech stream disconnected"),
        }
    }
    Ok(())
}

#[test]
fn interpolation_survives_a_gap_between_blocks() {
    let (tx, rx) = tokio::sync::mpsc::channel(2);
    let mut samples = Samples::new(rx, 32000);
    assert_eq!(samples.next(32000), Err(TryRecvError::Empty));
    tx.try_send(vec![16384]).unwrap();
    assert_eq!(samples.next(32000), Ok(0.));
    assert_eq!(samples.next(32000), Ok(0.25));
    assert_eq!(samples.next(32000), Err(TryRecvError::Empty));
    tx.try_send(vec![0]).unwrap();
    drop(tx);
    assert_eq!(samples.next(32000), Ok(0.5));
    assert_eq!(samples.next(32000), Ok(0.25));
    assert_eq!(samples.next(32000), Err(TryRecvError::Disconnected));
}
