using System.IO;
using UnityModManagerNet;

namespace RTNarrator
{
    public class Settings : UnityModManager.ModSettings
    {
        /// <summary>Master switch (hotkey: ToggleKey).</summary>
        public bool Enabled = true;

        /// <summary>Narration volume, up to 3 (300 %). At 2 it is about as loud as the game's own actors. A
        /// look-ahead limiter keeps peaks from clipping. Independent of the game's mixer.</summary>
        public float Volume = 2f;

        /// <summary>Playback speed, 0.5..2 (pitch is kept). Applies mid-line.</summary>
        public float Speed = 1f;

        /// <summary>Hold dialogue narration until the dialogue window is on screen, and pause it
        /// while the window is hidden (cutscenes inside a dialogue, Esc menu).</summary>
        public bool WaitForDialogWindow = true;

        /// <summary>Read the unquoted {n}...{/n} stage direction around lines the game voices itself.</summary>
        public bool Interstitial = true;

        /// <summary>Lower the game's music and ambience while the narrator speaks (Ducking.cs).</summary>
        public bool DuckGame = true;

        /// <summary>Log every line the game tries to voice to data/capture.tsv (for bug reports).</summary>
        public bool CaptureMode = false;

        /// <summary>Win32 virtual-key codes. 0x79 = F10, 0x7A = F11.</summary>
        public int ToggleKey = 0x79;
        public int StopKey = 0x7A;

        /// <summary>Port of the voice server on this PC.</summary>
        public int LivePort = 17600;

        /// <summary>Mood voices: the voice server picks each line's tone live with a small classifier
        /// (smoothed over the scene) and reads it with that mood's narrator voice (angry, menacing,
        /// disgusted, tense, sad, warm); calm lines use the plain narrator. Does nothing unless there are
        /// mood recordings in voices/narrator/moods.</summary>
        public bool LiveMoods = true;
        /// <summary>Quoted speech of a character who has recordings in voices/ is read in that voice.</summary>
        public bool CharacterVoices = true;

        // The narrator's own folder (voice server, models, line list). setup.ps1 writes its path to folder.txt
        // beside the DLL.
        private static string _home;

        internal static string Home => _home;
        internal static string DataFolder => Path.Combine(_home, "data");
        internal static string Python => Path.Combine(_home, ".venv", "Scripts", "python.exe");
        internal static string Script => Path.Combine(_home, "server", "live_server.py");
        internal static string ServerLog => Path.Combine(_home, "data", "logs", "voice_server.log");

        internal static void FindHome(string modFolder)
        {
            string file = Path.Combine(modFolder, "folder.txt");
            _home = File.Exists(file) ? File.ReadAllText(file).Trim() : "";
        }

        public override void Save(UnityModManager.ModEntry modEntry) => Save(this, modEntry);
    }
}
