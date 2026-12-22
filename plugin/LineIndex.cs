using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using Newtonsoft.Json.Linq;

namespace RTNarrator
{
    /// <summary>
    /// Which line the voice server should speak for a localized-string key.
    ///
    /// Line names (shared with server/clipkey.py and the server's line list):
    ///     &lt;key&gt;              line with one spoken form
    ///     &lt;key&gt;~&lt;variant&gt;    line whose text depends on runtime state ({mf|..}, {rt_mf|..}, {nc|..})
    ///     &lt;key&gt;@L / &lt;key&gt;@T  stage direction before / after a line the game voices itself
    /// variants.json lists the variants of each variable line with their normalized text; the variant
    /// is chosen by comparing against the text the game actually rendered, so none of the template
    /// rules have to be re-implemented here. live_lines.txt
    /// lists every name the server can speak. server/build_lines.py writes both.
    ///
    /// The files are read by <see cref="Refresh"/> on the voice server's watcher thread and swapped in
    /// as a whole; the game's thread only ever does dictionary lookups.
    /// </summary>
    internal sealed class LineIndex
    {
        private sealed class Variant
        {
            public string Id;
            public string[] Words;
        }

        private readonly string _folder;
        private volatile Dictionary<string, List<Variant>> _variants = new Dictionary<string, List<Variant>>();
        private volatile HashSet<string> _lines = new HashSet<string>();
        private DateTime _variantsStamp, _linesStamp;      // only touched by Refresh

        public string Error { get; private set; }
        public int VariantKeys => _variants.Count;
        public int LineCount => _lines.Count;

        public LineIndex(string folder)
        {
            _folder = folder ?? "";
        }

        /// <summary>The voice server is up and knows this line.</summary>
        public bool Exists(string name) => LiveServer.Usable && name != null && _lines.Contains(name);

        /// <summary>Name of the line to speak for <paramref name="key"/>, or null. <paramref name="rendered"/>
        /// is only invoked for variable lines (it runs the game's template engine).</summary>
        public string Resolve(string key, Func<string> rendered)
        {
            if (string.IsNullOrEmpty(key) || !LiveServer.Usable) return null;
            if (_variants.TryGetValue(key, out var variants) && variants.Count > 0)
            {
                string text = null;
                try { text = rendered?.Invoke(); } catch { }
                Variant best = Pick(variants, text) ?? variants[0];
                string name = key + "~" + best.Id;
                return Exists(name) ? name : null;
            }
            return Exists(key) ? key : null;
        }

        private static Variant Pick(List<Variant> variants, string text)
        {
            if (string.IsNullOrEmpty(text)) return null;
            string[] words = Words(text);
            Variant best = null;
            double bestScore = -1;
            foreach (var v in variants)
            {
                double s = Overlap(words, v.Words);
                if (s > bestScore) { bestScore = s; best = v; }
            }
            return best;
        }

        /// <summary>Multiset word overlap normalized by the longer side (Dice-like).</summary>
        private static double Overlap(string[] a, string[] b)
        {
            if (a.Length == 0 || b.Length == 0) return 0;
            var counts = new Dictionary<string, int>();
            foreach (var w in a) counts[w] = counts.TryGetValue(w, out int c) ? c + 1 : 1;
            int hit = 0;
            foreach (var w in b)
                if (counts.TryGetValue(w, out int c) && c > 0) { counts[w] = c - 1; hit++; }
            return (double)hit / Math.Max(a.Length, b.Length);
        }

        private static readonly Regex Tags = new Regex("<[^>]*>|\\{[^}]*\\}", RegexOptions.Compiled);
        private static readonly Regex NonWord = new Regex("[^a-z0-9']+", RegexOptions.Compiled);

        /// <summary>Must match server/clipkey.py words(): drop markup, lowercase, split.</summary>
        internal static string[] Words(string text)
        {
            string t = Tags.Replace(text ?? "", " ").ToLowerInvariant().Replace('’', '\'');
            t = NonWord.Replace(t, " ").Trim();
            return t.Length == 0 ? new string[0] : t.Split(' ');
        }

        /// <summary>Reads whichever of the two files is new or has changed. Not for the game's thread.
        /// Returns true if anything was loaded.</summary>
        public bool Refresh()
        {
            bool loaded = false;
            try
            {
                string vpath = Path.Combine(_folder, "variants.json");
                DateTime stamp = File.GetLastWriteTimeUtc(vpath);
                if (!File.Exists(vpath)) Error = "variants.json not found in " + _folder;
                else if (stamp != _variantsStamp)
                {
                    var map = new Dictionary<string, List<Variant>>();
                    if (JObject.Parse(File.ReadAllText(vpath, Encoding.UTF8))["variants"] is JObject vs)
                        foreach (var prop in vs.Properties())
                        {
                            var list = new List<Variant>();
                            foreach (var v in (JArray)prop.Value)
                                list.Add(new Variant { Id = (string)v["id"], Words = Words((string)v["text"] ?? "") });
                            map[prop.Name] = list;
                        }
                    _variants = map;
                    _variantsStamp = stamp;
                    Error = null;
                    loaded = true;
                }
                string lpath = Path.Combine(_folder, "live_lines.txt");
                stamp = File.GetLastWriteTimeUtc(lpath);
                if (stamp != _linesStamp && File.Exists(lpath))
                {
                    var set = new HashSet<string>(StringComparer.Ordinal);
                    foreach (string line in File.ReadLines(lpath, Encoding.UTF8))
                        if (line.Length > 0) set.Add(line.Trim());
                    _lines = set;
                    _linesStamp = stamp;
                    loaded = true;
                }
            }
            catch (Exception e)
            {
                Error = e.Message;
            }
            return loaded;
        }
    }
}
