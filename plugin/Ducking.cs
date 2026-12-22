using System;
using System.IO;
using System.Runtime.InteropServices;
using UnityEngine;

namespace RTNarrator
{
    /// <summary>
    /// Lowers the game's own sound while the narrator speaks, exactly as the game does for its voiced
    /// lines. The game has no code for that: its Wwise project says that any voice playing on the bus
    /// "DuckingDialogue" (where all recorded dialogue plays) lowers the music by 6 dB and two sound buses
    /// by 5 dB, down over 0.3 s, and that they come back over 0.5 s, half a second after the last voice.
    /// The narrator's voice does not go through Wwise, so this plays a silent sound on that bus for as
    /// long as it is heard; the sound engine then does the rest itself. Next to a real voice line it
    /// changes nothing (the bus lowers by 6 dB at most, however many voices play).
    ///
    /// The silent sound (Wwise's own Silence source), its event and its action are in a sound bank built
    /// here in memory; no game file is touched. Layout: Wwise bank version 145, as in the game's
    /// banks. If a game update changes the format, the bank is refused and the only
    /// consequence is that nothing is lowered.
    /// </summary>
    internal static class Ducking
    {
        private const uint BankVersion = 145, SfxLanguage = 0x17705D3E, ProjectId = 0x2788;
        private const uint DuckingDialogue = 0x88D54B74;             // the bus, FNV-1 of its name
        private const uint BankId = 0x5A170001, Silence = 0x5A170002, Sound = 0x5A170003, PlayAction = 0x5A170004, PlayEvent = 0x5A170005;
        private const float BridgeSeconds = 3f;

        private static GameObject _emitter;
        private static uint _playing;
        private static float _lastSpoke;
        private static bool _loaded, _failed;

        /// <summary>Called every frame. <paramref name="speaking"/>: the narrator is heard right now;
        /// <paramref name="lineComing"/>: the next line is being generated, so don't let the music come
        /// back up for the moment in between.</summary>
        public static void Update(bool speaking, bool lineComing)
        {
            float now = Time.realtimeSinceStartup;
            if (speaking) _lastSpoke = now;
            bool want = Main.Settings.DuckGame && (speaking || (_playing != 0 && lineComing && now - _lastSpoke < BridgeSeconds));
            if (want == (_playing != 0) || _failed) return;
            try
            {
                if (want) Start();
                else Stop();
            }
            catch (Exception e)
            {
                Fail(e.Message);
            }
        }

        public static void Stop()
        {
            if (_playing == 0) return;
            uint id = _playing;
            _playing = 0;
            AkSoundEngine.StopPlayingID(id);
        }

        private static void Start()
        {
            if (!_loaded && !Load()) return;
            if (_emitter == null)
            {
                _emitter = new GameObject("RTNarrator ducking");
                UnityEngine.Object.DontDestroyOnLoad(_emitter);
            }
            _playing = AkSoundEngine.PostEvent(PlayEvent, _emitter);
            if (_playing == 0 && Load())            // the game unloaded every bank since: load ours again
                _playing = AkSoundEngine.PostEvent(PlayEvent, _emitter);
            if (_playing == 0) Fail("the sound engine did not play the silent sound");
        }

        private static void Fail(string why)
        {
            _failed = true;
            Main.Log("The game's sound is not lowered while the narrator speaks: " + why);
        }

        private static bool Load()
        {
            if (!AkSoundEngine.IsInitialized()) return false;
            byte[] bank = BuildBank();
            IntPtr mem = Marshal.AllocHGlobal(bank.Length);
            try
            {
                Marshal.Copy(bank, 0, mem, bank.Length);
                AKRESULT r = AkSoundEngine.LoadBankMemoryCopy(mem, (uint)bank.Length, out uint _);
                _loaded = r == AKRESULT.AK_Success || r == AKRESULT.AK_BankAlreadyLoaded;
                if (!_loaded) Fail("the sound engine refused the bank (" + r + ")");
                return _loaded;
            }
            finally
            {
                Marshal.FreeHGlobal(mem);
            }
        }

        internal static byte[] BuildBank()
        {
            var ms = new MemoryStream();
            var w = new BinaryWriter(ms);

            Chunk(w, "BKHD", h =>
            {
                h.Write(BankVersion);
                h.Write(BankId);
                h.Write(SfxLanguage);
                h.Write(16u);                       // alignment
                h.Write(ProjectId);
                h.Write(0u);                        // an ordinary bank
                h.Write(new byte[16]);              // hash
            });
            Chunk(w, "HIRC", h =>
            {
                h.Write(4u);
                Item(h, 17, Silence, o =>           // the Silence source's settings
                {
                    o.Write(0x00650002u);           // plug-in
                    o.Write(12u);
                    o.Write(3600f);                 // seconds; stopped long before
                    o.Write(0f);
                    o.Write(0f);
                    o.Write(new byte[7]);           // no media, curves, states or property values
                });
                Item(h, 2, Sound, o =>
                {
                    o.Write(0x00650002u);
                    o.Write((byte)0);
                    o.Write(Silence);
                    o.Write(0u);
                    o.Write((byte)0);
                    o.Write(0u);                    // settings: none here, they are in the item above
                    o.Write(new byte[5]);           // no effects or metadata
                    o.Write(DuckingDialogue);
                    o.Write(0u);                    // no parent
                    o.Write((byte)0);
                    o.Write((byte)2);               // the two properties the game's dialogue mixer sets:
                    o.Write((byte)6);               //   make-up gain
                    o.Write((byte)23);              //   output bus volume
                    o.Write(1f);
                    o.Write(1.5f);
                    o.Write((byte)0);
                    o.Write((byte)0);               // 2D
                    o.Write(new byte[5]);           // no aux sends
                    o.Write(new byte[] { 0, 1, 0, 0, 0, 0 });
                    o.Write(new byte[4]);           // no states or curves
                });
                Item(h, 3, PlayAction, o =>
                {
                    o.Write((ushort)0x0403);        // play
                    o.Write(Sound);
                    o.Write(new byte[3]);
                    o.Write((byte)4);
                    o.Write(BankId);
                    o.Write(0u);
                });
                Item(h, 4, PlayEvent, o =>
                {
                    o.Write((byte)1);
                    o.Write(PlayAction);
                });
            });
            w.Flush();
            return ms.ToArray();
        }

        private static void Chunk(BinaryWriter w, string tag, Action<BinaryWriter> body)
        {
            foreach (char c in tag) w.Write((byte)c);
            byte[] b = Bytes(body);
            w.Write((uint)b.Length);
            w.Write(b);
        }

        private static void Item(BinaryWriter w, byte type, uint id, Action<BinaryWriter> body)
        {
            byte[] b = Bytes(body);
            w.Write(type);
            w.Write((uint)b.Length + 4);
            w.Write(id);
            w.Write(b);
        }

        private static byte[] Bytes(Action<BinaryWriter> body)
        {
            var ms = new MemoryStream();
            var w = new BinaryWriter(ms);
            body(w);
            w.Flush();
            return ms.ToArray();
        }
    }
}
