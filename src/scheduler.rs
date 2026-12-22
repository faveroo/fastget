//! Transfer-wide pacing and conservative multipart worker selection.
use std::time::Duration;
use tokio::sync::Mutex;

/// Gates successful writes across all workers of one transfer. No burst credit
/// accumulates during stalls. The HTTP library/OS can still buffer inbound data.
pub(crate) struct RateLimiter {
    bytes_per_second: Option<u64>,
    gate: Mutex<()>,
}
impl RateLimiter {
    pub(crate) fn new(rate: Option<u64>) -> Self {
        Self {
            bytes_per_second: rate.filter(|&n| n > 0),
            gate: Mutex::new(()),
        }
    }
    pub(crate) async fn acquire(&self, bytes: usize) {
        if let Some(rate) = self.bytes_per_second.filter(|_| bytes != 0) {
            let _guard = self.gate.lock().await;
            // Rounding up prevents granting more than the configured rate.
            let nanos = ((bytes as u128) * 1_000_000_000).div_ceil(u128::from(rate));
            let charge = Duration::new(
                (nanos / 1_000_000_000).min(u128::from(u64::MAX)) as u64,
                (nanos % 1_000_000_000) as u32,
            );
            // No absolute deadline is computed from the whole charge; this
            // avoids Instant overflow even for unusually large requests.
            let mut remaining = charge;
            let quantum = Duration::from_secs(1);
            while !remaining.is_zero() {
                let step = remaining.min(quantum);
                tokio::time::sleep(step).await;
                remaining -= step;
            }
        }
    }
}

/// Start at one worker. Probe one step higher only when throughput warrants it.
/// Respect the caller's ceiling; halve concurrency after congestion.
pub(crate) struct Adaptive {
    max: usize,
    workers: usize,
    enabled: bool,
    cooldown: u8,
    baseline: Option<f64>,
}
impl Adaptive {
    pub(crate) fn new(max: usize, enabled: bool) -> Self {
        let max = max.max(1);
        Self {
            max,
            workers: if enabled { 1 } else { max },
            enabled,
            cooldown: 0,
            baseline: None,
        }
    }
    pub(crate) fn workers(&self) -> usize {
        self.workers
    }
    pub(crate) fn observe(&mut self, bytes: u64, elapsed: Duration, congested: bool) {
        if !self.enabled {
            return;
        }
        if congested {
            self.workers = (self.workers / 2).max(1);
            self.cooldown = 2;
            self.baseline = None;
            return;
        }
        if self.cooldown != 0 {
            self.cooldown -= 1;
            return;
        }
        if elapsed.is_zero() || bytes == 0 {
            return;
        }
        let speed = bytes as f64 / elapsed.as_secs_f64();
        if self.baseline.is_some_and(|past| speed < past * 1.10) {
            self.workers = self.workers.saturating_sub(1).max(1);
            self.cooldown = 2;
            self.baseline = None;
        } else if self.workers < self.max {
            self.baseline = Some(speed);
            self.workers += 1;
        } else {
            self.baseline = None;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ramps_when_beneficial_and_backs_off_when_congested() {
        let mut s = Adaptive::new(3, true);
        let d = Duration::from_secs(1);
        assert_eq!(s.workers(), 1);
        s.observe(100, d, false);
        assert_eq!(s.workers(), 2);
        s.observe(180, d, false);
        assert_eq!(s.workers(), 3);
        s.observe(185, d, false);
        assert_eq!(s.workers(), 2);
        for _ in 0..2 {
            s.observe(200, d, false);
            assert_eq!(s.workers(), 2);
        }
        s.observe(200, d, false);
        assert_eq!(s.workers(), 3);
        s.observe(0, d, true);
        assert_eq!(s.workers(), 1);
    }

    #[test]
    fn fixed_mode_never_changes_worker_count() {
        let mut s = Adaptive::new(8, false);
        s.observe(0, Duration::ZERO, true);
        assert_eq!(s.workers(), 8);
    }

    #[tokio::test]
    async fn requests_are_charged_against_the_same_budget() {
        let limiter = RateLimiter::new(Some(2_000));
        let start = tokio::time::Instant::now();
        tokio::join!(limiter.acquire(50), limiter.acquire(50));
        assert!(start.elapsed() >= Duration::from_millis(50));
    }
}
