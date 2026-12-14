//! Periodic cycle scheduling for a soft-real-time PLC scan loop, plus jitter
//! statistics so the achieved determinism can be *measured* on the target PC.
//!
//! Scheduling uses absolute deadlines (`t0 + k*period`), so per-cycle
//! wake-up error does not accumulate into drift. The wait is a coarse OS
//! sleep up to `spin_margin` before the deadline, then a busy-wait.
//!
//! On Windows the coarse sleep uses a high-resolution waitable timer
//! (`CREATE_WAITABLE_TIMER_HIGH_RESOLUTION`, Windows 10 1803+), falling back
//! to `timeBeginPeriod(1)` + `Sleep`. The thread can be raised to
//! `THREAD_PRIORITY_TIME_CRITICAL`, registered with MMCSS ("Pro Audio") and
//! pinned to one CPU.
//!
//! None of this makes Windows a real-time OS: interrupt/DPC latency from
//! drivers is outside the application's control. The statistics are there
//! to verify a given machine, not to promise a bound.

use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy)]
pub struct CycleConfig {
    pub period: Duration,
    /// Busy-wait for this long before each deadline (0 = pure sleep).
    pub spin_margin: Duration,
    /// Raise thread priority / MMCSS on Windows; SCHED_FIFO is not attempted on Unix.
    pub elevate_priority: bool,
    /// Pin the calling thread to this logical CPU (Windows only).
    pub cpu: Option<usize>,
}

impl Default for CycleConfig {
    fn default() -> Self {
        Self {
            period: Duration::from_millis(10),
            spin_margin: Duration::from_micros(500),
            elevate_priority: true,
            cpu: None,
        }
    }
}

pub struct CycleTimer {
    cfg: CycleConfig,
    start: Instant,
    k: u64,
    pub overruns: u64,
    sleeper: platform::Sleeper,
}

impl CycleTimer {
    pub fn new(cfg: CycleConfig) -> Self {
        let sleeper = platform::Sleeper::new();
        if cfg.elevate_priority {
            platform::elevate_current_thread();
        }
        if let Some(cpu) = cfg.cpu {
            platform::pin_current_thread(cpu);
        }
        Self { cfg, start: Instant::now(), k: 0, overruns: 0, sleeper }
    }

    pub fn deadline(&self) -> Instant {
        self.start + self.cfg.period * (self.k as u32)
    }

    /// Wait for the next cycle start. Returns the lateness of the wake-up
    /// relative to its deadline. If the previous cycle overran one or more
    /// whole periods, the missed slots are skipped and counted as overruns
    /// (no burst catch-up, like a PLC cyclic task).
    pub fn wait_next(&mut self) -> Duration {
        self.k += 1;
        let now = Instant::now();
        let mut deadline = self.deadline();
        if now > deadline + self.cfg.period {
            let behind = (now - deadline).as_nanos() / self.cfg.period.as_nanos();
            self.k += behind as u64;
            self.overruns += behind as u64;
            deadline = self.deadline();
        }
        let coarse = deadline.checked_sub(self.cfg.spin_margin).unwrap_or(deadline);
        let now = Instant::now();
        if coarse > now {
            self.sleeper.sleep(coarse - now);
        }
        while Instant::now() < deadline {
            std::hint::spin_loop();
        }
        Instant::now().saturating_duration_since(deadline)
    }
}

/// Jitter statistics in microseconds.
#[derive(Debug, Clone, Default)]
pub struct JitterStats {
    samples_us: Vec<f64>,
}

#[derive(Debug, Clone)]
pub struct JitterSummary {
    pub cycles: usize,
    pub mean_us: f64,
    pub p50_us: f64,
    pub p99_us: f64,
    pub p999_us: f64,
    pub p9999_us: f64,
    pub max_us: f64,
    /// Fraction of cycles whose start was within `tolerance` of the deadline.
    pub within_tolerance: f64,
    pub tolerance_us: f64,
}

impl JitterStats {
    pub fn with_capacity(n: usize) -> Self {
        Self { samples_us: Vec::with_capacity(n) }
    }

    pub fn record(&mut self, lateness: Duration) {
        self.samples_us.push(lateness.as_secs_f64() * 1e6);
    }

    pub fn summary(&self, tolerance: Duration) -> Option<JitterSummary> {
        if self.samples_us.is_empty() {
            return None;
        }
        let mut s = self.samples_us.clone();
        s.sort_by(|a, b| a.partial_cmp(b).unwrap());
        let q = |p: f64| s[((s.len() as f64 - 1.0) * p).round() as usize];
        let tol = tolerance.as_secs_f64() * 1e6;
        Some(JitterSummary {
            cycles: s.len(),
            mean_us: s.iter().sum::<f64>() / s.len() as f64,
            p50_us: q(0.5),
            p99_us: q(0.99),
            p999_us: q(0.999),
            p9999_us: q(0.9999),
            max_us: *s.last().unwrap(),
            within_tolerance: s.iter().filter(|&&x| x <= tol).count() as f64 / s.len() as f64,
            tolerance_us: tol,
        })
    }
}

#[cfg(not(windows))]
mod platform {
    use std::time::Duration;
    pub struct Sleeper;
    impl Sleeper {
        pub fn new() -> Self {
            Sleeper
        }
        pub fn sleep(&mut self, d: Duration) {
            std::thread::sleep(d);
        }
    }
    pub fn elevate_current_thread() {}
    pub fn pin_current_thread(_cpu: usize) {}
}

#[cfg(windows)]
mod platform {
    use std::time::Duration;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::Media::{timeBeginPeriod, timeEndPeriod};
    use windows_sys::Win32::System::Threading::{
        AvSetMmThreadCharacteristicsW, CreateWaitableTimerExW, GetCurrentThread, SetThreadAffinityMask,
        SetThreadPriority, SetWaitableTimer, Sleep, WaitForSingleObject, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
        INFINITE, THREAD_PRIORITY_TIME_CRITICAL, TIMER_ALL_ACCESS,
    };

    pub struct Sleeper {
        timer: HANDLE,
        period_set: bool,
    }

    impl Sleeper {
        pub fn new() -> Self {
            // SAFETY: plain Win32 calls with valid arguments; handle checked below.
            let timer = unsafe {
                CreateWaitableTimerExW(
                    std::ptr::null(),
                    std::ptr::null(),
                    CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                    TIMER_ALL_ACCESS,
                )
            };
            let mut period_set = false;
            if timer.is_null() {
                // Older Windows: improve Sleep granularity to ~1 ms instead.
                period_set = unsafe { timeBeginPeriod(1) } == 0;
            }
            Sleeper { timer, period_set }
        }

        pub fn sleep(&mut self, d: Duration) {
            if !self.timer.is_null() {
                // Negative due time = relative, in 100 ns units.
                let due: i64 = -((d.as_nanos() / 100).max(1) as i64);
                unsafe {
                    if SetWaitableTimer(self.timer, &due, 0, None, std::ptr::null(), 0) != 0 {
                        WaitForSingleObject(self.timer, INFINITE);
                        return;
                    }
                }
            }
            unsafe { Sleep(d.as_millis() as u32) };
        }
    }

    impl Drop for Sleeper {
        fn drop(&mut self) {
            unsafe {
                if !self.timer.is_null() {
                    CloseHandle(self.timer);
                }
                if self.period_set {
                    timeEndPeriod(1);
                }
            }
        }
    }

    pub fn elevate_current_thread() {
        unsafe {
            SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);
            let task: Vec<u16> = "Pro Audio\0".encode_utf16().collect();
            let mut idx: u32 = 0;
            AvSetMmThreadCharacteristicsW(task.as_ptr(), &mut idx);
        }
    }

    pub fn pin_current_thread(cpu: usize) {
        if cpu < usize::BITS as usize {
            unsafe {
                SetThreadAffinityMask(GetCurrentThread(), 1usize << cpu);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn absolute_deadlines_do_not_drift() {
        let cfg = CycleConfig { period: Duration::from_millis(5), spin_margin: Duration::from_micros(300), elevate_priority: false, cpu: None };
        let mut t = CycleTimer::new(cfg);
        let t0 = Instant::now();
        for _ in 0..40 {
            t.wait_next();
        }
        let el = t0.elapsed();
        // 40 cycles x 5 ms = 200 ms; allow scheduler slack on CI but no cumulative drift.
        assert!(el >= Duration::from_millis(195), "{el:?}");
        assert!(el < Duration::from_millis(260), "{el:?}");
    }

    #[test]
    fn stats_percentiles() {
        let mut s = JitterStats::default();
        for i in 0..10_000u64 {
            s.record(Duration::from_micros(i % 100));
        }
        let sum = s.summary(Duration::from_micros(50)).unwrap();
        assert_eq!(sum.cycles, 10_000);
        assert!((sum.within_tolerance - 0.51).abs() < 1e-9);
        assert_eq!(sum.max_us, 99.0);
    }
}
