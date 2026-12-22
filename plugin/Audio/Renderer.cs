using System;

namespace RTNarrator.Audio
{
    /// <summary>
    /// Streamed voice -> time-stretched -> gain with a look-ahead peak limiter -> 16-bit PCM blocks.
    /// Gain and speed are read per block, so they can change while a line plays.
    ///
    /// Limiter: per sample, the gain that keeps |y| under the ceiling is t = min(G, ceil/|x|);
    /// h = minimum of t over the next La samples (look-ahead hold); g = mean of h over the last La
    /// samples (box attack, which provably keeps g &lt;= t at every peak); then a 60 ms release
    /// that only slows increases. With G &lt;= 1 and clips peaking near -2 dBFS it does nothing.
    /// </summary>
    internal sealed class Renderer
    {
        public const float Ceiling = 0.93f;      // about -0.6 dBFS

        private readonly Wsola _wsola;
        private readonly int _rate;
        private readonly int _la;                // look-ahead, 5 ms
        private readonly float _release;
        private readonly float[] _hop;

        private float[] _fifo = new float[8192]; // stretched samples not yet limited
        private int _fifoCount;
        private int[] _peaks = new int[2048];    // look-ahead peak candidates (see Render)

        private readonly float[] _hRing;         // last La look-ahead holds (box attack)
        private int _hPos;
        private double _hSum;
        private bool _primed;
        private float _g = 1f;
        private float _gainPrev = -1f;

        /// <summary>Feed it with <see cref="Feed"/>, then <see cref="EndOfStream"/>.</summary>
        public Renderer(int sampleRate)
        {
            _rate = sampleRate;
            _wsola = new Wsola(sampleRate);
            _hop = new float[_wsola.Hop];
            _la = Math.Max(8, sampleRate * 5 / 1000);
            _hRing = new float[_la];
            _release = (float)(1.0 - Math.Exp(-1.0 / (0.060 * sampleRate)));
        }

        public void Feed(float[] data, int count) => _wsola.Append(data, count);
        public void EndOfStream() => _wsola.EndOfStream();

        /// <summary>Nothing left to render.</summary>
        public bool Finished => _wsola.Done && _fifoCount == 0;

        /// <summary>Seconds of output that the input received so far still makes at the given speed.</summary>
        public double SecondsLeft(double speed) =>
            (_wsola.InputLeft / Math.Max(0.25, speed) + _fifoCount) / _rate;

        /// <summary>Renders up to <paramref name="max"/> samples into dst; returns how many (0 = finished).</summary>
        public int Render(short[] dst, int max, float gain, double speed)
        {
            if (gain < 0f) gain = 0f;
            // Keep La samples of look-ahead beyond the block, unless the stretch has finished.
            while (_fifoCount < max + _la && !_wsola.Done)
            {
                int n = _wsola.Next(_hop, speed);
                if (n <= 0) break;                       // finished, or waiting for streamed input
                Append(_hop, n);
            }
            int count = Math.Min(max, _fifoCount);
            if (!_wsola.Done) count = Math.Min(count, _fifoCount - _la);   // keep the limiter's look-ahead
            if (count <= 0) return 0;

            // The hold needs the peak of |x| over [i, i + La] for every i. _peaks[head..tail) keeps the
            // indices in that window that can still become its peak, loudest first, so the peak is always
            // at the head and each sample is looked at once.
            if (_peaks.Length < count + _la + 1) _peaks = new int[count + _la + 1];
            int head = 0, tail = 0, next = 0;

            float g0 = _gainPrev < 0f ? gain : _gainPrev;
            if (!_primed)
            {
                float h0 = Hold(PeakAhead(0, ref head, ref tail, ref next), g0);
                for (int i = 0; i < _la; i++) _hRing[i] = h0;
                _hSum = h0 * (double)_la;
                _g = h0;
                _primed = true;
            }

            for (int i = 0; i < count; i++)
            {
                float G = g0 + (gain - g0) * (i + 1) / count;   // ramp gain changes over the block
                float h = Hold(PeakAhead(i, ref head, ref tail, ref next), G);
                _hSum += h - _hRing[_hPos];
                _hRing[_hPos] = h;
                if (++_hPos == _la) _hPos = 0;
                float target = (float)(_hSum / _la);
                if (target < _g) _g = target;
                else _g += (target - _g) * _release;

                float y = _fifo[i] * _g;
                if (y > 1f) y = 1f; else if (y < -1f) y = -1f;
                dst[i] = (short)Math.Round(y * 32767f);
            }
            _gainPrev = gain;

            _fifoCount -= count;
            Array.Copy(_fifo, count, _fifo, 0, _fifoCount);
            return count;
        }

        /// <summary>Peak of |x| over [i, i + La]; i must not decrease between calls of one block.</summary>
        private float PeakAhead(int i, ref int head, ref int tail, ref int next)
        {
            for (int end = Math.Min(_fifoCount, i + _la + 1); next < end; next++)
            {
                float a = Math.Abs(_fifo[next]);
                while (tail > head && Math.Abs(_fifo[_peaks[tail - 1]]) <= a) tail--;
                _peaks[tail++] = next;
            }
            while (_peaks[head] < i) head++;
            return Math.Abs(_fifo[_peaks[head]]);
        }

        /// <summary>min over the look-ahead of min(G, Ceiling/|x_j|), from its peak.</summary>
        private static float Hold(float peak, float G) => peak * G <= Ceiling ? G : Ceiling / peak;

        private void Append(float[] src, int n)
        {
            if (_fifoCount + n > _fifo.Length)
                Array.Resize(ref _fifo, Math.Max(_fifo.Length * 2, _fifoCount + n));
            Array.Copy(src, 0, _fifo, _fifoCount, n);
            _fifoCount += n;
        }
    }
}
