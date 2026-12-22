using System;
using System.IO;
using System.Text;
using System.Threading;

namespace RTNarrator
{
    /// <summary>
    /// Capture mode: one TSV row per line the game asked to voice, to find lines the list is missing or has
    /// with a different text. Rows are written by a pool thread; the game never waits for the disk.
    /// </summary>
    internal static class Capture
    {
        private static string _path;
        private static readonly StringBuilder Pending = new StringBuilder();   // also the lock
        private static bool _writing;

        public static void Init(string dataFolder)
        {
            try { _path = Path.Combine(dataFolder, "capture.tsv"); }
            catch { _path = null; }
        }

        /// <summary><paramref name="text"/> runs the game's template engine; it is only called when capturing.</summary>
        public static void Log(string key, bool voiced, string clip, Func<string> text)
        {
            if (!Main.Settings.CaptureMode || _path == null) return;
            string rendered = "";
            try { rendered = text() ?? ""; } catch { }
            rendered = rendered.Replace("\t", " ").Replace("\r", " ").Replace("\n", "\\n");
            string row = string.Join("\t", DateTime.Now.ToString("s"), key, voiced ? "voiced" : "unvoiced",
                                     clip ?? "-", rendered) + "\n";
            lock (Pending)
            {
                Pending.Append(row);
                if (_writing) return;
                _writing = true;
            }
            ThreadPool.QueueUserWorkItem(_ => Write());
        }

        private static void Write()
        {
            while (true)
            {
                string rows;
                lock (Pending)
                {
                    if (Pending.Length == 0) { _writing = false; return; }
                    rows = Pending.ToString();
                    Pending.Clear();
                }
                try { File.AppendAllText(_path, rows, Encoding.UTF8); } catch { }
            }
        }
    }
}
