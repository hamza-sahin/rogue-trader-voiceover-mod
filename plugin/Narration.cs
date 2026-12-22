using System;
using System.Runtime.CompilerServices;
using HarmonyLib;
using Kingmaker;
using Kingmaker.Code.UI.MVVM.VM.Dialog.Dialog;
using Kingmaker.UI.Sound.Base;
using RTNarrator.Audio;
using UnityEngine;

namespace RTNarrator
{
    /// <summary>
    /// Owns the single narration voice: what is playing, the VoiceOverStatus handed back to the
    /// game for it, and the deferred steps around the game's own voice acting (lead-in narration
    /// before an actor, trailing narration after one). Every line streams from the voice server
    /// (server/live_server.py) while it is being made.
    ///
    /// Dialogue-window gate: a line from a surface dialogue (DialogVM) starts only once the game
    /// shows the dialogue window (DialogVM.IsVisible, steady for 0.3 s, which covers the 0.2 s
    /// fade-in) and two smooth frames have been drawn; it pauses while the window is hidden
    /// (cutscene inside a dialogue, Esc menu) and resumes when it is back. The game can
    /// show a dialogue's first cue and hide the window one frame later for a cutscene. Book and space
    /// events are not gated.
    /// </summary>
    internal static class Narration
    {
        private static readonly NarrationPlayer Player = new NarrationPlayer();

        // VoiceOverStatus keeps its timing in private fields; IsEnded is
        // "m_Play && Player.RealTime > m_StartTime". While our clip waits or loads, m_Play stays
        // false (not ended); while it plays, m_StartTime tracks now + time left, so the game's
        // book-event queue waits for it exactly as it waits for a Wwise voice line.
        private static readonly AccessTools.FieldRef<VoiceOverStatus, TimeSpan> StartTime =
            AccessTools.FieldRefAccess<VoiceOverStatus, TimeSpan>("m_StartTime");
        private static readonly AccessTools.FieldRef<VoiceOverStatus, bool> PlayFlag =
            AccessTools.FieldRefAccess<VoiceOverStatus, bool>("m_Play");

        private static readonly ConditionalWeakTable<VoiceOverStatus, object> Ours =
            new ConditionalWeakTable<VoiceOverStatus, object>();

        private const float ShownAfter = 0.3f;      // window steadily visible this long
        private const float SmoothFrame = 0.1f;     // a frame slower than this is a hitch
        private const float HitchGiveUp = 3f;       // shown but never smooth: start anyway
        private const float LoadTimeout = 20f;      // first audio can take seconds while the game loads the GPU

        // current clip
        private static VoiceOverStatus _status;
        private static int _token;
        private static bool _active;                // pending, loading or playing
        private static bool _requested;             // handed to the player
        private static bool _paused;
        private static bool _playing;               // heard since the last Update
        private static DialogVM _gate;              // window this clip waits for, or null
        private static int _smoothTicks;
        private static float _queuedAt, _requestedAt, _pausedAt;

        public static int Lines { get; private set; }
        public static int Failed { get; private set; }
        public static string LastReport { get; private set; }

        private static int _epoch;                  // bumped by every Stop(): cancels deferred steps
        private static Action _afterClip;
        private static int _afterClipEpoch;

        private static VoiceOverStatus _actor;      // game voice line we are waiting on
        private static string _trailName;
        private static DialogVM _trailGate;
        private static int _trailEpoch;
        private static float _trailStartBy, _trailDeadline;

        // dialogue window tracking
        private static DialogVM _cueVm;             // set only while DialogVM.HandleOnCueShow runs
        private static DialogVM _trackedVm;
        private static float _visibleSince = -1f;

        public static string LastPlayed { get; private set; }
        public static bool WaitingForWindow => _active && !_requested;

        /// <summary>The narrator is heard right now.</summary>
        public static bool Speaking => _playing && !_paused;

        /// <summary>A line is on its way (being generated) and its window is on screen.</summary>
        public static bool LineComing => _active && !_playing && WindowShown(Time.realtimeSinceStartup);

        public static bool IsOurs(VoiceOverStatus s) => s != null && Ours.TryGetValue(s, out _);

        /// <summary>The surface dialogue whose cue is being shown right now, or null.</summary>
        public static DialogVM SurfaceCue => _cueVm;

        public static void BeginSurfaceCue(DialogVM vm)
        {
            _cueVm = vm;
            if (vm != null && vm != _trackedVm)
            {
                _trackedVm = vm;
                _visibleSince = -1f;      // count the fade-in from the next frame
            }
        }

        public static void EndSurfaceCue() => _cueVm = null;

        /// <summary>Start a line (now, or once <paramref name="gate"/>'s window is shown);
        /// returns the VoiceOverStatus handed to the game for it.</summary>
        public static VoiceOverStatus Play(string clipName, DialogVM gate = null)
        {
            StopClipOnly();
            _token++;
            var status = new VoiceOverStatus(Game.Instance.Player.RealTime);   // m_Play false: not ended
            Ours.Add(status, null);
            _status = status;
            _gate = Main.Settings.WaitForDialogWindow ? gate : null;
            _active = true;
            _requested = false;
            _paused = false;
            _smoothTicks = 0;
            _queuedAt = Time.realtimeSinceStartup;
            LastPlayed = clipName;
            // Send the request now, so generation overlaps the wait for the dialogue window.
            Player.Play(clipName, _token, hold: true, speaker: Main.Settings.CharacterVoices ? CurrentSpeaker() : null);
            if (_gate == null) Request();
            return status;
        }

        /// <summary>Who is talking in the current dialogue cue: "CharacterName|BlueprintName", or null.
        /// The game sets DialogController.CurrentSpeaker before it shows the cue (PlayBasicCue), so this
        /// is the speaker of the line being started. The voice server matches it against its companions.</summary>
        private static string CurrentSpeaker()
        {
            try
            {
                var unit = Game.Instance?.DialogController?.CurrentSpeaker;
                if (unit == null) return null;
                return unit.CharacterName + "|" + unit.Blueprint?.name;
            }
            catch (Exception e)
            {
                Main.Log("speaker lookup failed: " + e.Message);
                return null;
            }
        }

        /// <summary>Play a clip, then run <paramref name="then"/> (unless the dialog moved on).</summary>
        public static VoiceOverStatus PlayThen(string clipName, DialogVM gate, Action then)
        {
            var s = Play(clipName, gate);
            _afterClip = then;
            _afterClipEpoch = _epoch;
            return s;
        }

        /// <summary>After the game's own voice line <paramref name="actor"/> ends, play a trailing clip.</summary>
        public static void QueueAfterActor(VoiceOverStatus actor, string clipName, DialogVM gate)
        {
            _actor = actor;
            _trailName = clipName;
            _trailGate = gate;
            _trailEpoch = _epoch;
            float now = Time.realtimeSinceStartup;
            _trailStartBy = now + 3f;      // Wwise reports the duration asynchronously
            _trailDeadline = now + 180f;   // runaway guard
        }

        /// <summary>The game moved to another cue or closed the dialog (also F11 and F10 off).</summary>
        public static void Stop()
        {
            _epoch++;
            _afterClip = null;
            _actor = null;
            _trailName = null;
            StopClipOnly();
        }

        private static void StopClipOnly()
        {
            if (_active && !_requested && _gate != null)
                Main.Log($"{LastPlayed}: dropped after waiting {Time.realtimeSinceStartup - _queuedAt:0.0} s for the dialogue window");
            if (_active) Player.Stop();
            _active = false;
            _playing = false;
            _requested = false;
            EndStatus(_status);
            _status = null;
        }

        private static void Request()
        {
            float now = Time.realtimeSinceStartup;
            if (_gate != null && now - _queuedAt > 0.5f)
                Main.Log($"{LastPlayed}: held {now - _queuedAt:0.0} s until the dialogue window was on screen");
            _requested = true;
            _requestedAt = now;
            Player.Release(_token);
        }

        private static void EndStatus(VoiceOverStatus s)
        {
            if (s == null || Game.Instance?.Player == null) return;
            StartTime(s) = Game.Instance.Player.RealTime - TimeSpan.FromSeconds(1);
            PlayFlag(s) = true;
        }

        /// <summary>Called every frame from UMM's OnUpdate.</summary>
        public static void Update()
        {
            float now = Time.realtimeSinceStartup;
            NarrationPlayer.Gain = Main.Settings.Volume;
            NarrationPlayer.Speed = Main.Settings.Speed;
            NarrationPlayer.Port = Main.Settings.LivePort;
            NarrationPlayer.Moods = Main.Settings.LiveMoods;
            TrackWindow(now);

            if (_active)
            {
                if (!_requested)
                {
                    if (GateOpen(now)) Request();
                }
                else
                {
                    Player.Snapshot(out int token, out NarrationPlayer.Phase phase, out double remaining);
                    _playing = token == _token && phase == NarrationPlayer.Phase.Playing;
                    if (token == _token)
                    {
                        if (phase == NarrationPlayer.Phase.Playing)
                        {
                            bool hide = _gate != null && !WindowShown(now);
                            if (hide != _paused)
                            {
                                _paused = hide;
                                Player.SetPaused(hide);
                                if (hide) _pausedAt = now;
                                else
                                {
                                    Main.Log($"{LastPlayed}: paused {now - _pausedAt:0.0} s while the dialogue window was hidden");
                                }
                            }
                            if (_status != null && Game.Instance?.Player != null)
                            {
                                StartTime(_status) = Game.Instance.Player.RealTime + TimeSpan.FromSeconds(remaining + 0.1);
                                PlayFlag(_status) = true;
                            }
                        }
                        else if (phase == NarrationPlayer.Phase.Ended || phase == NarrationPlayer.Phase.Failed)
                        {
                            LastReport = Player.Report ?? Player.LastError;
                            if (phase == NarrationPlayer.Phase.Ended) Lines++; else Failed++;
                            Main.Log($"{LastPlayed}: {LastReport}");
                            Finish();
                        }
                        else if (now - _requestedAt > LoadTimeout)
                        {
                            Main.Log($"{LastPlayed}: did not start within {LoadTimeout:0} s ({Player.LastError}); skipped");
                            Failed++;
                            Player.Stop();
                            Finish();
                        }
                    }
                    else if (now - _requestedAt > LoadTimeout)
                    {
                        Main.Log($"{LastPlayed}: the audio thread did not answer in time; skipped");
                        Player.Stop();
                        Finish();
                    }
                }
            }

            if (_trailName != null)
            {
                if (_trailEpoch != _epoch) { _trailName = null; _actor = null; return; }
                bool actorDone;
                try { actorDone = _actor == null || _actor.IsEnded; } catch { actorDone = true; }
                // IsEnded stays false until Wwise reports the duration; if that never comes,
                // narrate anyway after a short grace period rather than dropping the line.
                bool stuck = now > _trailDeadline;
                if (actorDone || stuck || (now > _trailStartBy && _actor != null && !PlayFlag(_actor)))
                {
                    string n = _trailName;
                    var g = _trailGate;
                    _trailName = null;
                    _actor = null;
                    if (Main.Lines.Exists(n)) Play(n, g);
                }
            }
        }

        private static void Finish()
        {
            _active = false;
            _playing = false;
            _requested = false;
            EndStatus(_status);
            _status = null;
            var then = _afterClip;
            _afterClip = null;
            if (then != null && _afterClipEpoch == _epoch)
            {
                try { then(); } catch (Exception e) { Main.Log("deferred step failed: " + e); }
            }
        }

        private static void TrackWindow(float now)
        {
            if (_trackedVm == null) return;
            bool visible;
            try { visible = _trackedVm.IsVisible.Value; } catch { visible = true; }
            if (!visible) _visibleSince = -1f;
            else if (_visibleSince < 0f) _visibleSince = now;
        }

        private static bool WindowShown(float now) =>
            _gate == null || _gate != _trackedVm ||          // unknown window: fail open
            (_visibleSince >= 0f && now - _visibleSince >= ShownAfter);

        private static bool GateOpen(float now)
        {
            if (_gate == null) return true;
            bool shown = WindowShown(now);
            _smoothTicks = shown && Time.unscaledDeltaTime < SmoothFrame ? _smoothTicks + 1 : 0;
            if (_smoothTicks >= 2) return true;
            return shown && now - _visibleSince > HitchGiveUp;
        }
    }
}
