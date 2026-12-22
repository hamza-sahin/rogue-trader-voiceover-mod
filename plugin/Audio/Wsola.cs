using System;

namespace RTNarrator.Audio
{
    /// <summary>
    /// Streaming WSOLA time-stretch (waveform-similarity overlap-add): changes speed without
    /// changing pitch. Feed it with <see cref="Append"/> and <see cref="EndOfStream"/>; it hands out
    /// output one hop at a time, so the speed can change between hops (the slider works mid-line).
    ///
    /// Frames are 32 ms periodic-Hann windows at 50 % overlap (sums to exactly 1). Each frame starts
    /// within +-8 ms of its nominal input position. If the natural continuation of the previous frame
    /// is in that range it is used as is: no other start can correlate better with it (Cauchy-Schwarz),
    /// so searching would only find it again. Otherwise the best match (normalised cross-correlation)
    /// is searched. At speed 1 the continuation is always in range, so the output is the input sample
    /// for sample, apart from a 16 ms fade-in at the very start.
    /// </summary>
    internal sealed class Wsola
    {
        private readonly int _hop;       // synthesis hop = half a frame
        private readonly int _frame;
        private readonly int _tol;
        private readonly float[] _win;
        private readonly float[] _acc;

        // Input positions are absolute (samples since the start of the line); _x holds [_base, _len).
        private float[] _x;
        private int _base;
        private int _len;
        private bool _eos;
        private double _nominal;         // nominal input position of the next frame
        private int _prev = -1;          // input start of the previous frame

        public Wsola(int sampleRate)
        {
            _x = new float[sampleRate * 4];
            _hop = Math.Max(64, sampleRate * 16 / 1000);
            _frame = 2 * _hop;
            _tol = Math.Max(16, sampleRate * 8 / 1000);
            _win = new float[_frame];
            for (int i = 0; i < _frame; i++)
                _win[i] = (float)(0.5 - 0.5 * Math.Cos(2.0 * Math.PI * i / _frame));
            _acc = new float[_frame];
        }

        public int Hop => _hop;
        public bool Done { get; private set; }

        /// <summary>Input samples not yet consumed (for the remaining-time estimate).</summary>
        public double InputLeft => Math.Max(0.0, _len - _nominal);

        public void Append(float[] data, int count)
        {
            if (_eos || count <= 0) return;
            int held = _len - _base;
            if (held + count > _x.Length)
            {
                // Nothing before the previous frame or the search range is read again: drop it first.
                int keep = Math.Min(_len, Math.Max(_base, Math.Min(_prev < 0 ? 0 : _prev, (int)_nominal - _tol)));
                held = _len - keep;
                float[] to = held + count > _x.Length ? new float[Math.Max(_x.Length * 2, held + count)] : _x;
                Array.Copy(_x, keep - _base, to, 0, held);
                _x = to;
                _base = keep;
            }
            Array.Copy(data, 0, _x, held, count);
            _len += count;
        }

        public void EndOfStream() => _eos = true;

        /// <summary>
        /// Writes the next <see cref="Hop"/> output samples to dst; returns 0 when finished and -1 when
        /// the input has not yet buffered everything the next frame may read.
        /// </summary>
        public int Next(float[] dst, double speed)
        {
            if (Done) return 0;
            if (!_eos)
            {
                // The frame may start anywhere in [nominal - tol, nominal + tol] or at the natural
                // continuation, and reads a whole frame from there: wait until all of it is here.
                int nomHi = (int)Math.Ceiling(_nominal) + _tol;
                int start = _prev < 0 ? 0 : Math.Max(nomHi, _prev + _hop);
                if (start + _frame > _len) return -1;
            }
            if (_nominal >= _len)
            {
                // Tail: the falling half of the last frame.
                Array.Copy(_acc, 0, dst, 0, _hop);
                Done = true;
                return _hop;
            }

            int a = 0;
            if (_prev >= 0)
            {
                int c = _prev + _hop;                       // natural continuation
                int nom = (int)Math.Round(_nominal);
                int lo = Math.Max(0, nom - _tol), hi = nom + _tol;
                a = c >= lo && c <= hi ? c : BestStart(c, lo, hi);
            }

            for (int i = 0, n = Math.Min(_frame, _len - a), x = a - _base; i < n; i++)
                _acc[i] += _win[i] * _x[x + i];
            Array.Copy(_acc, 0, dst, 0, _hop);
            Array.Copy(_acc, _hop, _acc, 0, _hop);
            Array.Clear(_acc, _hop, _hop);

            _prev = a;
            _nominal += _hop * Math.Max(0.25, Math.Min(4.0, speed));
            return _hop;
        }

        /// <summary>The start in [lo, hi] that best continues the frame that would naturally start at c.</summary>
        private int BestStart(int c, int lo, int hi)
        {
            // Coarse pass: every 4th offset, every 2nd sample.
            int coarse = lo;
            double coarseScore = double.NegativeInfinity;
            for (int a = lo; a <= hi; a += 4)
            {
                double s = Score(a, c, 2);
                if (s > coarseScore) { coarseScore = s; coarse = a; }
            }

            // Fine pass around the coarse winner, full resolution. A later offset must be clearly better.
            int best = coarse;
            double bestScore = double.NegativeInfinity;
            for (int a = Math.Max(lo, coarse - 3); a <= Math.Min(hi, coarse + 3); a++)
            {
                double s = Score(a, c, 1);
                if (s > bestScore * (1.0 + 1e-6) + 1e-12) { bestScore = s; best = a; }
            }
            return best;
        }

        /// <summary>Cross-correlation of x[a..a+hop) with x[c..c+hop), normalised by the candidate's
        /// energy; input past the end of the line counts as silence.</summary>
        private double Score(int a, int c, int step)
        {
            double num = 0, den = 0;
            int na = Math.Min(_hop, _len - a), nc = Math.Min(_hop, _len - c), xa = a - _base, xc = c - _base;
            for (int i = 0; i < na; i += step)
            {
                float va = _x[xa + i];
                if (i < nc) num += va * _x[xc + i];
                den += va * va;
            }
            return den > 0 ? num / Math.Sqrt(den) : 0;
        }
    }
}
