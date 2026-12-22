using System;
using System.Runtime.InteropServices;

namespace RTNarrator.Audio
{
    /// <summary>
    /// Minimal winmm waveOut stream: 16-bit mono PCM, a ring of buffers in unmanaged memory,
    /// polled for WHDR_DONE (no callbacks, so nothing calls back into Mono from a driver thread).
    /// Rogue Trader disables Unity's own audio, and winmm already worked in-process for MCI.
    /// </summary>
    internal sealed class WaveOut : IDisposable
    {
        private const int WAVE_MAPPER = -1;
        private const int CALLBACK_NULL = 0;
        private const int WHDR_DONE = 0x1;
        private const int TIME_BYTES = 0x4;
        private const int TIME_SAMPLES = 0x2;

        [StructLayout(LayoutKind.Sequential)]
        private struct WAVEFORMATEX
        {
            public ushort wFormatTag, nChannels;
            public uint nSamplesPerSec, nAvgBytesPerSec;
            public ushort nBlockAlign, wBitsPerSample, cbSize;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct WAVEHDR
        {
            public IntPtr lpData;
            public uint dwBufferLength, dwBytesRecorded;
            public IntPtr dwUser;
            public uint dwFlags, dwLoops;
            public IntPtr lpNext, reserved;
        }

        [StructLayout(LayoutKind.Explicit, Size = 12)]
        private struct MMTIME
        {
            [FieldOffset(0)] public uint wType;
            [FieldOffset(4)] public uint value;
        }

        [DllImport("winmm.dll")] private static extern int waveOutOpen(out IntPtr hwo, int deviceId, ref WAVEFORMATEX fmt, IntPtr callback, IntPtr instance, int flags);
        [DllImport("winmm.dll")] private static extern int waveOutPrepareHeader(IntPtr hwo, IntPtr hdr, int size);
        [DllImport("winmm.dll")] private static extern int waveOutUnprepareHeader(IntPtr hwo, IntPtr hdr, int size);
        [DllImport("winmm.dll")] private static extern int waveOutWrite(IntPtr hwo, IntPtr hdr, int size);
        [DllImport("winmm.dll")] private static extern int waveOutReset(IntPtr hwo);
        [DllImport("winmm.dll")] private static extern int waveOutClose(IntPtr hwo);
        [DllImport("winmm.dll")] private static extern int waveOutPause(IntPtr hwo);
        [DllImport("winmm.dll")] private static extern int waveOutRestart(IntPtr hwo);
        [DllImport("winmm.dll")] private static extern int waveOutGetPosition(IntPtr hwo, ref MMTIME t, int size);

        private static readonly int HdrSize = Marshal.SizeOf(typeof(WAVEHDR));
        private static readonly int FlagsOffset = (int)Marshal.OffsetOf(typeof(WAVEHDR), "dwFlags");

        private sealed class Buf
        {
            public IntPtr Hdr, Data;
            public bool Queued, Prepared;
        }

        private IntPtr _hwo;
        private readonly Buf[] _bufs;
        private readonly int _bufSamples;
        private long _written;      // samples handed to the driver
        private bool _paused;

        public int SampleRate { get; }

        private WaveOut(IntPtr hwo, int rate, int buffers, int bufSamples)
        {
            _hwo = hwo;
            SampleRate = rate;
            _bufSamples = bufSamples;
            _bufs = new Buf[buffers];
            for (int i = 0; i < buffers; i++)
                _bufs[i] = new Buf { Hdr = Marshal.AllocHGlobal(HdrSize), Data = Marshal.AllocHGlobal(bufSamples * 2) };
        }

        /// <summary>Opens the default output device, or returns null with an error.</summary>
        public static WaveOut Open(int sampleRate, int buffers, int bufSamples, out string error)
        {
            var fmt = new WAVEFORMATEX
            {
                wFormatTag = 1, nChannels = 1, nSamplesPerSec = (uint)sampleRate,
                nAvgBytesPerSec = (uint)(sampleRate * 2), nBlockAlign = 2, wBitsPerSample = 16, cbSize = 0
            };
            int rc = waveOutOpen(out IntPtr hwo, WAVE_MAPPER, ref fmt, IntPtr.Zero, IntPtr.Zero, CALLBACK_NULL);
            if (rc != 0) { error = "waveOutOpen failed: MMRESULT " + rc; return null; }
            error = null;
            return new WaveOut(hwo, sampleRate, buffers, bufSamples);
        }

        /// <summary>Buffers the driver still holds.</summary>
        public int QueuedCount
        {
            get
            {
                int n = 0;
                foreach (var b in _bufs) if (IsQueued(b)) n++;
                return n;
            }
        }

        private bool IsQueued(Buf b)
        {
            if (!b.Queued) return false;
            if ((Marshal.ReadInt32(b.Hdr, FlagsOffset) & WHDR_DONE) != 0) b.Queued = false;
            return b.Queued;
        }

        /// <summary>Queues samples if a buffer is free; false if all are busy.</summary>
        public bool TryWrite(short[] pcm, int count, out string error)
        {
            error = null;
            foreach (var b in _bufs)
            {
                if (IsQueued(b)) continue;
                if (b.Prepared) { waveOutUnprepareHeader(_hwo, b.Hdr, HdrSize); b.Prepared = false; }
                count = Math.Min(count, _bufSamples);
                Marshal.Copy(pcm, 0, b.Data, count);
                var h = new WAVEHDR { lpData = b.Data, dwBufferLength = (uint)(count * 2) };
                Marshal.StructureToPtr(h, b.Hdr, false);
                int rc = waveOutPrepareHeader(_hwo, b.Hdr, HdrSize);
                if (rc != 0) { error = "waveOutPrepareHeader: MMRESULT " + rc; return false; }
                b.Prepared = true;
                rc = waveOutWrite(_hwo, b.Hdr, HdrSize);
                if (rc != 0) { error = "waveOutWrite: MMRESULT " + rc; return false; }
                b.Queued = true;
                _written += count;
                return true;
            }
            return false;
        }

        /// <summary>Samples written but not yet played.</summary>
        public long Pending
        {
            get
            {
                var t = new MMTIME { wType = TIME_SAMPLES };
                if (waveOutGetPosition(_hwo, ref t, 12) != 0) return QueuedCount * (long)_bufSamples;
                long played = t.wType == TIME_SAMPLES ? t.value : t.wType == TIME_BYTES ? t.value / 2 : _written;
                return Math.Max(0, _written - played);
            }
        }

        public void SetPaused(bool paused)
        {
            if (paused == _paused || _hwo == IntPtr.Zero) return;
            _paused = paused;
            if (paused) waveOutPause(_hwo); else waveOutRestart(_hwo);
        }

        public void Dispose()
        {
            if (_hwo != IntPtr.Zero)
            {
                waveOutReset(_hwo);
                foreach (var b in _bufs)
                    if (b.Prepared) { waveOutUnprepareHeader(_hwo, b.Hdr, HdrSize); b.Prepared = false; }
                waveOutClose(_hwo);
                _hwo = IntPtr.Zero;
            }
            foreach (var b in _bufs)
            {
                if (b.Hdr != IntPtr.Zero) { Marshal.FreeHGlobal(b.Hdr); b.Hdr = IntPtr.Zero; }
                if (b.Data != IntPtr.Zero) { Marshal.FreeHGlobal(b.Data); b.Data = IntPtr.Zero; }
            }
        }
    }
}
