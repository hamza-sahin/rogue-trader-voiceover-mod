using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace RTNarrator.Audio
{
    /// <summary>
    /// One live line from server/live_server.py: connects to 127.0.0.1:port, asks for a line
    /// clip by name and receives 24 kHz 16-bit PCM in frames (int32 length + payload; 0 = end,
    /// negative = error text) on its own reader thread. The audio thread drains <see cref="TryTake"/>.
    /// Closing the connection tells the server to stop generating.
    /// </summary>
    internal sealed class LiveStream
    {
        public const int Rate = 24000;

        private readonly ConcurrentQueue<float[]> _chunks = new ConcurrentQueue<float[]>();
        private readonly Stopwatch _clock = Stopwatch.StartNew();
        private readonly int _port;
        private readonly string _clip;
        private readonly bool _moods;
        private readonly string _speaker;
        private TcpClient _tcp;
        private volatile bool _closed;
        private volatile bool _done;
        private volatile string _error;
        private long _firstTicks = -1;

        public LiveStream(int port, string clip, bool moods = true, string speaker = null)
        {
            _port = port;
            _clip = clip;
            _moods = moods;
            _speaker = speaker;
            new Thread(Run) { IsBackground = true, Name = "RTNarrator live" }.Start();
        }

        /// <summary>The reader has finished (end of line, error or closed).</summary>
        public bool ReaderDone => _done;
        public string Error => _error;

        /// <summary>Seconds from the request to the first audio, or -1.</summary>
        public double FirstAudioSeconds
        {
            get
            {
                long t = Interlocked.Read(ref _firstTicks);
                return t < 0 ? -1 : (double)t / Stopwatch.Frequency;
            }
        }

        public bool TryTake(out float[] chunk) => _chunks.TryDequeue(out chunk);

        public void Close()
        {
            _closed = true;
            try { _tcp?.Close(); } catch { }
        }

        private void Run()
        {
            try
            {
                _tcp = new TcpClient { NoDelay = true };
                IAsyncResult ar = _tcp.BeginConnect("127.0.0.1", _port, null, null);
                if (!ar.AsyncWaitHandle.WaitOne(1500)) throw new TimeoutException("voice server did not answer");
                _tcp.EndConnect(ar);
                if (_closed) return;
                NetworkStream s = _tcp.GetStream();
                byte[] req = Encoding.UTF8.GetBytes("{\"op\":\"speak\",\"clip\":\"" + Escape(_clip) + "\",\"moods\":" + (_moods ? "true" : "false")
                    + (_speaker != null ? ",\"speaker\":\"" + Escape(_speaker) + "\"" : "") + "}\n");
                s.Write(req, 0, req.Length);

                var head = new byte[4];
                byte[] buf = new byte[0];
                while (!_closed)
                {
                    ReadExact(s, head, 4);
                    int n = BitConverter.ToInt32(head, 0);
                    if (n == 0) break;
                    if (n < 0)
                    {
                        var msg = new byte[Math.Min(-n, 8192)];
                        ReadExact(s, msg, msg.Length);
                        _error = Encoding.UTF8.GetString(msg);
                        break;
                    }
                    if (buf.Length < n) buf = new byte[n];
                    ReadExact(s, buf, n);
                    int count = n / 2;
                    var f = new float[count];
                    for (int i = 0; i < count; i++)
                        f[i] = (short)(buf[2 * i] | (buf[2 * i + 1] << 8)) / 32768f;
                    if (Interlocked.Read(ref _firstTicks) < 0) Interlocked.Exchange(ref _firstTicks, _clock.ElapsedTicks);
                    _chunks.Enqueue(f);
                }
            }
            catch (Exception e)
            {
                if (!_closed) _error = e.Message;
            }
            finally
            {
                _done = true;
                try { _tcp?.Close(); } catch { }
            }
        }

        private static void ReadExact(NetworkStream s, byte[] buf, int n)
        {
            int got = 0;
            while (got < n)
            {
                int r = s.Read(buf, got, n - got);
                if (r <= 0) throw new InvalidOperationException("voice server closed the connection");
                got += r;
            }
        }

        internal static string Escape(string v)
        {
            var sb = new StringBuilder(v.Length + 8);
            foreach (char c in v)
            {
                if (c == '"' || c == '\\') sb.Append('\\').Append(c);
                else if (c < ' ') sb.AppendFormat("\\u{0:x4}", (int)c);
                else sb.Append(c);
            }
            return sb.ToString();
        }
    }
}
