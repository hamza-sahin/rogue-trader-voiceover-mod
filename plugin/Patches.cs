using System;
using System.Collections.Generic;
using System.Reflection;
using HarmonyLib;
using Kingmaker.Code.UI.MVVM.VM.Dialog.Dialog;
using Kingmaker.Localization;
using Kingmaker.UI.Sound;
using Kingmaker.UI.Sound.Base;
using Kingmaker.Visual.Sound;
using UnityEngine;

namespace RTNarrator
{
    /// <summary>
    /// The single choke point. Every dialogue cue (DialogVM.HandleOnCueShow), space-event cue
    /// (SpaceEventVM) and book-event cue (BookEventVM's voice queue) is voiced by calling
    /// VoiceOverPlayer.PlayVoiceOver(LocalizedString, target) -- voiced or not; for unvoiced lines
    /// the game's call simply returns null. (Game version 1.7.1.)
    ///
    ///   unvoiced line the voice server knows -> narrate it, return a VoiceOverStatus timed to it, skip the game
    ///   voiced line            -> the actor plays; our @L stage direction goes before it, @T after it
    ///   anything else (or the voice server not ready yet) -> untouched
    /// </summary>
    [HarmonyPatch]
    internal static class PlayVoiceOverPatch
    {
        [ThreadStatic] private static bool _releasing;

        private static IEnumerable<MethodBase> TargetMethods()
        {
            yield return AccessTools.Method(typeof(VoiceOverPlayer), nameof(VoiceOverPlayer.PlayVoiceOver),
                new[] { typeof(LocalizedString), typeof(MonoBehaviour) });
            yield return AccessTools.Method(typeof(VoiceOverPlayer), nameof(VoiceOverPlayer.PlayVoiceOver),
                new[] { typeof(LocalizedString), typeof(GameObject) });
        }

        private static bool Prefix(MethodBase __originalMethod, object[] __args, LocalizedString text,
                                   ref VoiceOverStatus __result, ref State __state)
        {
            __state = null;
            if (_releasing) return true;
            try
            {
                if (!Main.Active || text == null) return true;
                LocalizedString ls = LocalizedString.Dereference(text);
                string key = ls?.Key;
                if (string.IsNullOrEmpty(key)) return true;

                bool voiced = !string.IsNullOrEmpty(text.GetVoiceOverSound());
                var lines = Main.Lines;
                DialogVM gate = Narration.SurfaceCue;   // non-null only for surface-dialogue cues
                string shown = null;                    // the text on screen, rendered at most once
                Func<string> render = () => shown ?? (shown = text.Text);

                if (!voiced)
                {
                    string clip = lines.Resolve(key, render);
                    Capture.Log(key, voiced, clip, render);
                    if (clip == null) return true;
                    __result = Narration.Play(clip, gate);
                    return false;
                }

                // Voiced by the game. Narrate the stage direction the actor never reads.
                Capture.Log(key, voiced, null, render);
                if (!Main.Settings.Interstitial) return true;
                string trail = lines.Exists(key + "@T") ? key + "@T" : null;
                if (lines.Exists(key + "@L"))
                {
                    var args = (object[])__args.Clone();
                    var method = __originalMethod;
                    __result = Narration.PlayThen(key + "@L", gate, () =>
                    {
                        VoiceOverStatus actor;
                        _releasing = true;
                        try { actor = (VoiceOverStatus)method.Invoke(null, args); }
                        finally { _releasing = false; }
                        if (trail != null && actor != null)
                            Narration.QueueAfterActor(actor, trail, gate);
                    });
                    return false;
                }
                if (trail != null) __state = new State { Trail = trail, Gate = gate };
                return true;
            }
            catch (Exception e)
            {
                Main.Log("PlayVoiceOver prefix failed: " + e);
                return true;
            }
        }

        private static void Postfix(VoiceOverStatus __result, State __state)
        {
            if (__state?.Trail == null || __result == null) return;
            try
            {
                Narration.QueueAfterActor(__result, __state.Trail, __state.Gate);
            }
            catch (Exception e) { Main.Log("PlayVoiceOver postfix failed: " + e); }
        }

        internal sealed class State
        {
            public string Trail;
            public DialogVM Gate;
        }
    }

    /// <summary>
    /// DialogVM.HandleOnCueShow builds the surface dialogue's cue and calls PlayVoiceOver. Marking
    /// the call tells the narration which dialogue window a line belongs to, so it can wait for that
    /// window to be on screen (book and space events have their own view models and are not marked).
    /// </summary>
    [HarmonyPatch(typeof(DialogVM), nameof(DialogVM.HandleOnCueShow))]
    internal static class DialogCueShowPatch
    {
        private static void Prefix(DialogVM __instance)
        {
            try { Narration.BeginSurfaceCue(__instance); } catch (Exception e) { Main.Log("cue show prefix failed: " + e); }
        }

        private static Exception Finalizer(Exception __exception)
        {
            Narration.EndSurfaceCue();
            return __exception;
        }
    }

    /// <summary>
    /// SoundState.StopDialog posts Wwise's "StopDialog" event; the game calls it at the start of
    /// every cue (DialogController.PlayCue) and when a dialog ends. Same moment, same meaning for us.
    /// </summary>
    [HarmonyPatch(typeof(SoundState), nameof(SoundState.StopDialog))]
    internal static class StopDialogPatch
    {
        private static void Postfix()
        {
            try { Narration.Stop(); } catch (Exception e) { Main.Log("StopDialog postfix failed: " + e); }
        }
    }

    /// <summary>BookEventVM.ClearCues stops the playing voice line through its status.</summary>
    [HarmonyPatch(typeof(VoiceOverStatus), nameof(VoiceOverStatus.Stop))]
    internal static class VoiceOverStatusStopPatch
    {
        private static bool Prefix(VoiceOverStatus __instance)
        {
            if (!Narration.IsOurs(__instance)) return true;
            try { Narration.Stop(); } catch (Exception e) { Main.Log("status stop failed: " + e); }
            return false;   // ours has no Wwise playing id
        }
    }
}
