using System;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using HarmonyLib;
using UnityEngine;
using UnityModManagerNet;

namespace RTNarrator
{
    public static class Main
    {
        internal static UnityModManager.ModEntry Mod;
        internal static Settings Settings;
        internal static LineIndex Lines;
        private static Harmony _harmony;
        private static bool _toggleDown, _stopDown;

        /// <summary>Mod enabled in UMM and narration switched on.</summary>
        internal static bool Active => Mod != null && Mod.Enabled && Settings != null && Settings.Enabled;

        public static bool Load(UnityModManager.ModEntry modEntry)
        {
            Mod = modEntry;
            Settings = UnityModManager.ModSettings.Load<Settings>(modEntry);
            Settings.Volume = Clamp(Settings.Volume, 0f, MaxVolume, 2f);
            Settings.Speed = Clamp(Settings.Speed, MinSpeed, MaxSpeed, 1f);
            Settings.FindHome(modEntry.Path);
            Lines = new LineIndex(Settings.DataFolder);
            Capture.Init(Settings.DataFolder);

            modEntry.OnToggle = OnToggle;
            modEntry.OnGUI = OnGUI;
            modEntry.OnSaveGUI = e => Settings.Save(e);
            modEntry.OnUpdate = OnUpdate;

            _harmony = new Harmony(modEntry.Info.Id);
            _harmony.PatchAll(Assembly.GetExecutingAssembly());
            Log("Harmony patches applied: " + string.Join(", ",
                _harmony.GetPatchedMethods().Select(m => m.DeclaringType?.Name + "." + m.Name)));
            Log($"Volume {Settings.Volume * 100:0}%, speed {Settings.Speed:0.00}x, moods {(Settings.LiveMoods ? "on" : "off")}, character voices {(Settings.CharacterVoices ? "on" : "off")}, " +
                $"wait for dialogue window: {Settings.WaitForDialogWindow}");
            LiveServer.Apply(modEntry.Enabled);
            return true;
        }

        internal const float MaxVolume = 3f, MinSpeed = 0.5f, MaxSpeed = 2f;

        private static float Clamp(float v, float lo, float hi, float fallback) =>
            float.IsNaN(v) || float.IsInfinity(v) ? fallback : Math.Max(lo, Math.Min(hi, v));

        internal static void Log(string msg) => Mod?.Logger.Log(msg);

        private static bool OnToggle(UnityModManager.ModEntry entry, bool value)
        {
            if (!value)
            {
                Narration.Stop();
                Ducking.Stop();
            }
            LiveServer.Apply(value);
            return true;
        }

        private static void OnUpdate(UnityModManager.ModEntry entry, float dt)
        {
            try
            {
                Narration.Update();
                Ducking.Update(Narration.Speaking, Narration.LineComing);
                if (!GameHasFocus()) return;
                // Ctrl+F10 opens UnityModManager's own window: not our toggle.
                bool mod = KeyDown(0x11) || KeyDown(0x12);   // Ctrl, Alt
                bool t = !mod && KeyDown(Settings.ToggleKey), s = !mod && KeyDown(Settings.StopKey);
                if (t && !_toggleDown)
                {
                    Settings.Enabled = !Settings.Enabled;
                    if (!Settings.Enabled) Narration.Stop();
                    Log("Narration " + (Settings.Enabled ? "on" : "off"));
                }
                if (s && !_stopDown) Narration.Stop();
                _toggleDown = t;
                _stopDown = s;
            }
            catch (Exception e)
            {
                Log("OnUpdate failed: " + e);
            }
        }

        private static void OnGUI(UnityModManager.ModEntry entry)
        {
            Settings.Enabled = GUILayout.Toggle(Settings.Enabled, " Narrate unvoiced lines (F10 toggles, F11 stops)");
            bool moods = GUILayout.Toggle(Settings.LiveMoods,
                " Match the narrator's tone to each line's mood" +
                (LiveServer.State == "ready" ? LiveServer.Moods.Length > 0 ? $" ({LiveServer.Moods})" : " (this voice has no mood recordings)" : ""));
            if (moods != Settings.LiveMoods)
            {
                Settings.LiveMoods = moods;
                Log("Moods: " + (moods ? "on" : "off"));
                if (moods) LiveServer.WantMoods();
            }
            Settings.CharacterVoices = GUILayout.Toggle(Settings.CharacterVoices, " Characters with recordings speak their own lines" +
                (LiveServer.State == "ready" ? LiveServer.Characters.Length > 0 ? $" ({LiveServer.Characters})" : " (there are none yet)" : ""));
            Settings.Interstitial = GUILayout.Toggle(Settings.Interstitial, " Read stage direction around voiced lines");
            Settings.WaitForDialogWindow = GUILayout.Toggle(Settings.WaitForDialogWindow,
                " Wait until the dialogue window is on screen (and pause while it is hidden)");
            Settings.DuckGame = GUILayout.Toggle(Settings.DuckGame,
                " Lower the game's music and ambience while the narrator speaks, as the game does for its own voiced lines");
            Settings.CaptureMode = GUILayout.Toggle(Settings.CaptureMode, " Log lines to capture.tsv (for bug reports)");
            GUILayout.BeginHorizontal();
            GUILayout.Label($"Volume {Settings.Volume * 100:0}%", GUILayout.Width(110));
            float v = GUILayout.HorizontalSlider(Settings.Volume, 0f, MaxVolume, GUILayout.Width(300));
            Settings.Volume = (float)Math.Round(v * 20f) / 20f;               // 5 % steps
            if (GUILayout.Button("200%", GUILayout.Width(60))) Settings.Volume = 2f;
            GUILayout.EndHorizontal();
            GUILayout.BeginHorizontal();
            GUILayout.Label($"Speed {Settings.Speed:0.00}x", GUILayout.Width(110));
            float sp = GUILayout.HorizontalSlider(Settings.Speed, MinSpeed, MaxSpeed, GUILayout.Width(300));
            Settings.Speed = (float)Math.Round(sp * 20f) / 20f;               // 0.05x steps
            if (GUILayout.Button("1x", GUILayout.Width(60))) Settings.Speed = 1f;
            GUILayout.EndHorizontal();
            GUILayout.Label("Volume and speed apply to the line already playing (after about half a second). " +
                            "200 % is about as loud as the game's actors; pitch is kept at any speed.");
            GUILayout.Space(8);
            GUILayout.BeginHorizontal();
            GUILayout.Label("Voice server: " + LiveServer.StatusText, GUILayout.Width(470));
            if (GUILayout.Button("Restart voice server", GUILayout.Width(160))) LiveServer.Restart();
            GUILayout.EndHorizontal();
            GUILayout.Label($"This session: {Narration.Lines} lines narrated, {Narration.Failed} failed. " +
                            $"Last line: {Narration.LastPlayed ?? "-"}" + (Narration.WaitingForWindow ? " (waiting for the dialogue window)" : "") +
                            $" — {Narration.LastReport ?? "-"}");
            GUILayout.Label("Lines start about 0.4-1 s after they appear. Until the voice server is ready (about 20 s " +
                            "after the game starts) lines are not narrated." + (Lines.Error != null ? " Line list: " + Lines.Error : ""));
        }

        [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int vKey);
        [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);

        private static bool KeyDown(int vk) => vk > 0 && (GetAsyncKeyState(vk) & 0x8000) != 0;

        private static readonly uint OwnPid = (uint)System.Diagnostics.Process.GetCurrentProcess().Id;

        private static bool GameHasFocus()
        {
            GetWindowThreadProcessId(GetForegroundWindow(), out uint pid);
            return pid == OwnPid;
        }
    }
}
