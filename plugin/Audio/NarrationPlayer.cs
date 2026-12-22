using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Threading;

namespace RTNarrator.Audio
{
    /// <summary>
    /// Plays one narration line at a time on its own thread: the voice server's stream
    /// (<see cref="LiveStream"/>) -> Renderer (time-stretch, gain, limiter) -> WaveOut. Nothing here
    /// touches Unity, and the game's main thread never waits on it: it posts commands and reads a
    /// snapshot each frame.
    ///
    /// The request goes out at once; playback starts when released and 0.3 s is buffered; an
    /// underrun waits for 0.8 s more (1.5 s from the second one), so a server that is only just
    /// keeping up stutters once or twice rather than at every chunk.
    /// </summary>
    internal sealed class NarrationPlayer
    {
        public enum Phase { Idle, Loading, Playing, Ended, Failed }

        /// <summary>Live settings, read for every block (about 60 ms).</summary>
        public static volatile float Gain = 1f;
        public static volatile float Speed = 1f;
        public static volatile int Port = 17600;

        /// <summary>Ask the server to pick each line's tone (mood voices).</summary>
        public static volatile bool Moods = true;

        /// <summary>The voice comes out about 5.7 dB quieter than the old pre-generated clips the
        /// volume setting was tuned on (-26 vs -20.5 LUFS on the same lines); this keeps it there.</summary>
        public const float Level = 1.9f;

        private const double Prebuffer = 0.3;       // seconds buffered before a line starts
        private const double StallLimit = 12.0;     // no new audio for this long: end the line
        private const int Buffers = 8;
        private const int BufferMs = 60;

        private readonly BlockingCollection<Action> _queue = new BlockingCollection<Action>();
        private readonly object _lock = new object();

        // worker-thread state
        private WaveOut _wave;
        private bool _wavePaused;
        private Renderer _renderer;
        private short[] _pcm;
        private int _tailLeft;
        private bool _paused;
        private int _activeToken;
        private LiveStream _stream;
        private bool _hold, _started, _rebuffer, _eosFed, _got;
        private int _underruns;
        private double _startDelay;
        private double _target;                     // seconds to buffer before (re)starting
        private readonly Stopwatch _clock = new Stopwatch();
        private readonly Stopwatch _sinceData = new Stopwatch();

        // published state (under _lock)
        private int _token;
        private Phase _phase = Phase.Idle;
        private double _remaining;

        public string LastError { get; private set; }

        /// <summary>How the last line went (set before its Ended/Failed is published).</summary>
        public string Report { get; private set; }

        public NarrationPlayer()
        {
            var t = new Thread(Run) { IsBackground = true, Name = "RTNarrator audio" };
            t.SetApartmentState(ApartmentState.STA);
            t.Start();
        }

        /// <summary>Request a line now; it plays once <see cref="Release"/> is called (or at once
        /// if <paramref name="hold"/> is false).</summary>
        public void Play(string line, int token, bool hold, string speaker = null) => _queue.Add(() => Start(line, token, hold, speaker));

        public void Release(int token) => _queue.Add(() => { if (_stream != null && _activeToken == token) _hold = false; });
        public void Stop() => _queue.Add(StopActive);
        public void SetPaused(bool paused) => _queue.Add(() => ApplyPause(paused));

        public void Snapshot(out int token, out Phase phase, out double remaining)
        {
            lock (_lock) { token = _token; phase = _phase; remaining = _remaining; }
        }

        private void Publish(int token, Phase phase, double remaining)
        {
            lock (_lock) { _token = token; _phase = phase; _remaining = remaining; }
        }

        // ------------------------------------------------------------------ worker thread

        private void Run()
        {
            while (true)
            {
                if (_queue.TryTake(out Action a, _stream != null ? 15 : Timeout.Infinite))
                {
                    try { a(); }
                    catch (Exception e) { LastError = e.Message; }
                }
                try { if (_stream != null) Service(); }
                catch (Exception e)
                {
                    LastError = "playback failed: " + e.Message;
                    int tok = _activeToken;
                    StopActive();
                    Publish(tok, Phase.Failed, 0);
                }
            }
        }

        private void Start(string line, int token, bool hold, string speaker)
        {
            try
            {
                StopActive();
                _activeToken = token;
                _paused = false;
                Report = null;
                Publish(token, Phase.Loading, 0);
                _hold = hold;
                _started = false;
                _rebuffer = true;
                _eosFed = false;
                _got = false;
                _underruns = 0;
                _startDelay = -1;
                _target = Prebuffer;
                _clock.Restart();
                _sinceData.Restart();
                _stream = new LiveStream(Port, line, Moods, speaker);
                _renderer = new Renderer(LiveStream.Rate);
                _pcm = new short[LiveStream.Rate * BufferMs / 1000];
                _tailLeft = LiveStream.Rate * 120 / 1000;
                _wave = WaveOut.Open(LiveStream.Rate, Buffers, _pcm.Length, out string why);
                if (_wave == null) throw new InvalidOperationException(why);
                _wave.SetPaused(true);              // nothing is queued until the line is released
                _wavePaused = true;
            }
            catch (Exception e)
            {
                Fail(token, "could not start: " + e.Message);
            }
        }

        private void Fail(int token, string why)
        {
            StopActive();
            Report = LastError = "failed (" + why + ")";
            Publish(token, Phase.Failed, 0);
        }

        private void Service()
        {
            while (_stream.TryTake(out float[] c)) { _renderer.Feed(c, c.Length); _got = true; _sinceData.Restart(); }
            if (!_eosFed && _stream.ReaderDone)
            {
                while (_stream.TryTake(out float[] c)) { _renderer.Feed(c, c.Length); _got = true; }
                if (!_got)
                {
                    // Still held for the dialogue window: report only once released.
                    if (_hold) { Publish(_activeToken, Phase.Loading, 0); return; }
                    Fail(_activeToken, _stream.Error ?? "no audio");
                    return;
                }
                _renderer.EndOfStream();
                _eosFed = true;
            }
            if (!_eosFed && _got && _sinceData.Elapsed.TotalSeconds > StallLimit)
            {
                _renderer.EndOfStream();             // server stalled mid-line: finish what we have
                _eosFed = true;
                _stream.Close();
            }

            double speed = Speed;
            if (_hold || _paused)
            {
                Publish(_activeToken, _started ? Phase.Playing : Phase.Loading, _started ? Remaining(speed) : 0);
                return;
            }
            if (_rebuffer && (_renderer.SecondsLeft(speed) >= _target || _eosFed))
            {
                _rebuffer = false;
                if (!_started)
                {
                    _started = true;
                    _startDelay = _clock.Elapsed.TotalSeconds;
                }
            }
            if (!_rebuffer)
            {
                Fill(speed, Gain * Level);
                if (_wavePaused) { _wave.SetPaused(false); _wavePaused = false; }
                if (!_eosFed && _wave.QueuedCount == 0)
                {
                    _underruns++;
                    _rebuffer = true;
                    _target = _underruns == 1 ? 0.8 : 1.5;
                }
            }

            if (_eosFed && _renderer.Finished && _tailLeft <= 0 && _wave.QueuedCount == 0)
            {
                int tok = _activeToken;
                double first = _stream.FirstAudioSeconds;
                string err = _stream.Error;
                Report = $"first audio {first:0.00} s, started {_startDelay:0.00} s after the request, " +
                         $"{_underruns} underrun{(_underruns == 1 ? "" : "s")}" + (err != null ? ", stream error: " + err : "");
                StopActive();
                Publish(tok, Phase.Ended, 0);
                return;
            }
            Publish(_activeToken, _started ? Phase.Playing : Phase.Loading, _started ? Remaining(speed) : 0);
        }

        /// <summary>While the stream is still coming, keep a second in hand so the game never sees
        /// the line as ended during an underrun; the game re-reads this every frame.</summary>
        private double Remaining(double speed) =>
            _renderer.SecondsLeft(speed) + (double)(_wave.Pending + Math.Max(0, _tailLeft)) / _wave.SampleRate +
            (_eosFed ? 0 : 1.0);

        private void Fill(double speed, float gain)
        {
            while (_wave.QueuedCount < Buffers)
            {
                int n;
                bool tail = false;
                if (!_renderer.Finished)
                {
                    n = _renderer.Render(_pcm, _pcm.Length, gain, speed);
                    if (n <= 0)
                    {
                        if (_renderer.Finished) continue;   // on to the silent tail
                        break;                              // nothing yet: try again next pass
                    }
                }
                else if (_tailLeft > 0)
                {
                    // ~120 ms of silence after the line: a buffer reported done may still be in
                    // the audio engine, and closing the device would cut the last syllable.
                    n = Math.Min(_tailLeft, _pcm.Length);
                    Array.Clear(_pcm, 0, n);
                    tail = true;
                }
                else break;
                if (!_wave.TryWrite(_pcm, n, out string err))
                {
                    if (err != null) throw new InvalidOperationException(err);
                    break;
                }
                if (tail) _tailLeft -= n;
            }
        }

        private void ApplyPause(bool paused)
        {
            if (paused == _paused) return;
            _paused = paused;
            if (_wave != null && !_wavePaused) _wave.SetPaused(paused);
        }

        private void StopActive()
        {
            if (_stream != null) { _stream.Close(); _stream = null; }
            _wavePaused = false;
            if (_wave != null) { _wave.Dispose(); _wave = null; }
            _renderer = null;
            _paused = false;
        }
    }
}
