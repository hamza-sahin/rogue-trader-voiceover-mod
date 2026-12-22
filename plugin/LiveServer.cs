using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using Newtonsoft.Json.Linq;

namespace RTNarrator
{
    /// <summary>
    /// Starts, watches and stops server/live_server.py (the narrator's voice) while the mod is enabled.
    /// A background thread pings it every second or two and keeps the line list (Main.Lines) up to date;
    /// nothing here blocks the game. The server also exits by itself when the game does (it watches our
    /// process id).
    ///
    /// The venv's python.exe is a launcher that runs the real interpreter as a child process, so
    /// stopping goes through the server's own "quit" request, then a tree kill as a backup.
    /// </summary>
    internal static class LiveServer
    {
        private static readonly object Lock = new object();
        private static readonly object ProcessLock = new object();     // one start or stop at a time
        private static readonly AutoResetEvent Wake = new AutoResetEvent(false);
        private static Thread _thread;
        private static volatile bool _want;
        private static volatile bool _autoStartUsed;
        private static volatile bool _restarting;
        private static Process _proc;
        private static int _serverPid;

        /// <summary>off, starting, loading, warming, ready, error</summary>
        public static volatile string State = "off";
        public static volatile string Detail = "";

        /// <summary>Mood and character voices the server has, as it lists them; empty until it is ready.</summary>
        public static volatile string Moods = "", Characters = "";

        public static bool Usable => _want && State == "ready";

        public static string StatusText
        {
            get
            {
                switch (State)
                {
                    case "off": return "off";
                    case "starting": return "starting the voice server...";
                    case "loading": return "loading the voice (about 20 s)..." + (Detail.Length > 0 ? " " + Detail : "");
                    case "warming": return "warming up...";
                    case "ready": return "ready";
                    default: return "error: " + Detail;
                }
            }
        }

        /// <summary>Switch the server on or off (mod enabled or disabled).</summary>
        public static void Apply(bool want)
        {
            lock (Lock)
            {
                if (want == _want) return;
                _want = want;
                if (want)
                {
                    _autoStartUsed = false;
                    State = "starting";
                    Detail = "";
                    if (_thread == null)
                    {
                        _thread = new Thread(Loop) { IsBackground = true, Name = "RTNarrator live server" };
                        _thread.Start();
                    }
                }
            }
            Wake.Set();
            if (!want) new Thread(StopServer) { IsBackground = true }.Start();
        }

        public static void Restart()
        {
            _restarting = true;
            State = "starting";
            Detail = "";
            new Thread(() =>
            {
                StopServer();
                Thread.Sleep(1000);
                _autoStartUsed = false;
                _restarting = false;
                Wake.Set();
            }) { IsBackground = true }.Start();
        }

        /// <summary>Moods were just switched on: have the server load its tone classifier now, if it
        /// was started without it, rather than at the next line.</summary>
        public static void WantMoods() =>
            ThreadPool.QueueUserWorkItem(_ => { try { Request("{\"op\":\"moods\"}", 500, out string _); } catch { } });

        private static void Loop()
        {
            var sinceFiles = new Stopwatch();
            while (true)
            {
                try
                {
                    if (!_want)
                    {
                        State = "off";
                        Wake.WaitOne();
                        continue;
                    }
                    if (_restarting)
                    {
                        Wake.WaitOne(500);
                        continue;
                    }
                    if (Ping(out string state, out string detail, out int pid))
                    {
                        // The line list must be in before State says "ready": lines are looked up from then on.
                        if (state == "ready" && (State != "ready" || sinceFiles.Elapsed.TotalSeconds > 30))
                        {
                            var lines = Main.Lines;
                            if (lines.Refresh())
                                Main.Log($"Data folder: {Settings.DataFolder} ({lines.Error ?? "ok"}, {lines.LineCount} lines, {lines.VariantKeys} variable)");
                            else if (lines.LineCount == 0)
                                Main.Log($"Data folder: {Settings.DataFolder} ({lines.Error ?? "live_lines.txt not found"})");
                            sinceFiles.Restart();
                        }
                        State = state;
                        Detail = detail ?? "";
                        _serverPid = pid;
                    }
                    else
                    {
                        Process p = _proc;
                        bool running = p != null && !HasExited(p);
                        if (!running && !_autoStartUsed)
                        {
                            _autoStartUsed = true;
                            Start();
                            State = "starting";
                        }
                        else if (!running)
                        {
                            State = "error";
                            Detail = (p != null ? "the voice server stopped (exit code " + SafeExit(p) + "). " : "") +
                                     "See " + Settings.ServerLog + "; press Restart to try again.";
                        }
                        else
                        {
                            State = "starting";
                        }
                    }
                }
                catch (Exception e)
                {
                    State = "error";
                    Detail = e.Message;
                }
                Wake.WaitOne(State == "ready" ? 2000 : 1000);
            }
        }

        private static void Start()
        {
            var s = Main.Settings;
            if (Settings.Home.Length == 0) throw new FileNotFoundException("The mod does not know where the narrator is installed. Run setup.cmd in its folder.");
            foreach (string need in new[] { Settings.Python, Settings.Script })
                if (!File.Exists(need)) throw new FileNotFoundException(need + " not found. If you moved the narrator's folder, run setup.cmd in it again.");
            string args = $"-u \"{Settings.Script}\" --parent-pid {Process.GetCurrentProcess().Id} --port {s.LivePort}";
            // Moods off: don't load the tone classifier (~1 GB of memory) until they are switched on.
            if (!s.LiveMoods) args += " --moods-off";
            var psi = new ProcessStartInfo(Settings.Python, args)
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                WorkingDirectory = Settings.Home,
            };
            lock (ProcessLock) _proc = Process.Start(psi);
            Main.Log($"Started the voice server (pid {_proc?.Id}); its log is {Settings.ServerLog}");
        }

        private static void StopServer()
        {
            lock (ProcessLock) StopRunning();
            if (!_want) State = "off";
            Main.Log("Voice server stopped");
        }

        private static void StopRunning()
        {
            Process p = _proc;
            int pid = _serverPid;
            _proc = null;
            _serverPid = 0;
            try
            {
                Request("{\"op\":\"quit\"}", 500, out _);
            }
            catch { }
            Thread.Sleep(800);
            if (p != null && !HasExited(p))
            {
                try
                {
                    var k = Process.Start(new ProcessStartInfo("taskkill", $"/T /F /PID {p.Id}")
                    { UseShellExecute = false, CreateNoWindow = true });
                    k?.WaitForExit(5000);
                }
                catch { }
            }
            if (pid > 0)
            {
                try
                {
                    var sp = Process.GetProcessById(pid);
                    if (sp.ProcessName.StartsWith("python", StringComparison.OrdinalIgnoreCase)) sp.Kill();
                }
                catch { }
            }
        }

        private static bool Ping(out string state, out string detail, out int pid)
        {
            state = null; detail = null; pid = 0;
            if (!Request("{\"op\":\"ping\"}", 400, out string reply) || string.IsNullOrEmpty(reply)) return false;
            var j = JObject.Parse(reply);
            state = (string)j["state"];
            detail = (string)j["detail"];
            pid = (int?)j["pid"] ?? 0;
            Moods = Join(j["moods"]);
            Characters = Join(j["characters"]);
            return state != null;
        }

        private static string Join(JToken list) => list is JArray a ? string.Join(", ", a.Select(x => (string)x)) : "";

        private static bool Request(string json, int timeoutMs, out string reply)
        {
            reply = null;
            using (var tcp = new TcpClient())
            {
                IAsyncResult ar = tcp.BeginConnect("127.0.0.1", Main.Settings.LivePort, null, null);
                if (!ar.AsyncWaitHandle.WaitOne(timeoutMs) || !tcp.Connected) return false;
                tcp.EndConnect(ar);
                tcp.ReceiveTimeout = 2000;
                NetworkStream ns = tcp.GetStream();
                byte[] b = Encoding.UTF8.GetBytes(json + "\n");
                ns.Write(b, 0, b.Length);
                try { reply = new StreamReader(ns, Encoding.UTF8).ReadLine(); }
                catch (IOException) { }
                reply = reply?.Trim() ?? "";
                return true;
            }
        }

        private static bool HasExited(Process p)
        {
            try { return p.HasExited; } catch { return true; }
        }

        private static string SafeExit(Process p)
        {
            try { return p.ExitCode.ToString(); } catch { return "?"; }
        }
    }
}
