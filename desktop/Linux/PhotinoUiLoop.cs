#if LINUX
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

[assembly: System.Runtime.CompilerServices.InternalsVisibleTo("LinuxHostTests")]

namespace DofusFarm.Engine
{
    /// <summary>Owns the one GTK thread shared by all Photino client windows.</summary>
    internal static class PhotinoUiLoop
    {
        private sealed class WorkItem
        {
            public Action Action;
            public Action<Exception> Failed;
        }

        private static readonly object Gate = new object();
        private static readonly Queue<WorkItem> Pending = new Queue<WorkItem>();
        // Native GLib retains this delegate until the source is removed. Keep a
        // managed root for the whole host lifetime; no per-call GCHandle leaks.
        private static readonly SourceCallback DrainCallback = Drain;
        private static Thread _thread;
        private static bool _initialized;
        private static bool _stopRequested;
        private static bool _stopping;
        private static uint _sourceId;
        private static Exception _failure;

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate int SourceCallback(IntPtr data);

        [DllImport("libgtk-3.so.0", CallingConvention = CallingConvention.Cdecl)]
        private static extern int gtk_init_check(IntPtr argc, IntPtr argv);
        [DllImport("libX11.so.6", CallingConvention = CallingConvention.Cdecl)]
        private static extern int XInitThreads();
        [DllImport("libgtk-3.so.0", CallingConvention = CallingConvention.Cdecl)]
        private static extern void gtk_main();
        [DllImport("libgtk-3.so.0", CallingConvention = CallingConvention.Cdecl)]
        private static extern void gtk_main_quit();
        [DllImport("libglib-2.0.so.0", CallingConvention = CallingConvention.Cdecl)]
        private static extern uint g_idle_add(SourceCallback callback, IntPtr data);
        [DllImport("libglib-2.0.so.0", CallingConvention = CallingConvention.Cdecl)]
        private static extern int g_source_remove(uint tag);

        internal static bool OnUiThread { get { return Thread.CurrentThread == _thread; } }

        public static void Post(Action action, Action<Exception> failed = null)
        {
            if (action == null) return;
            Exception rejected = null;
            lock (Gate)
            {
                if (_stopRequested || _failure != null)
                    rejected = _failure ?? new ObjectDisposedException("Photino UI loop");
                else
                {
                    Pending.Enqueue(new WorkItem { Action = action, Failed = failed });
                    if (_thread == null)
                    {
                        _thread = new Thread(Run) { IsBackground = true, Name = "Photino-GTK" };
                        _thread.Start();
                    }
                    if (_initialized) ScheduleDrain();
                }
            }
            if (rejected != null) ReportFailure(failed, rejected);
        }

        // Caller owns Gate. GLib schedules the callback on the GTK main context;
        // unlike invoking a delegate directly, producers never run window work.
        private static void ScheduleDrain()
        {
            if (_sourceId == 0) _sourceId = g_idle_add(DrainCallback, IntPtr.Zero);
        }

        private static void Run()
        {
            try
            {
                XInitThreads();
                if (gtk_init_check(IntPtr.Zero, IntPtr.Zero) == 0)
                    throw new InvalidOperationException("GTK could not open the display for client windows.");
                lock (Gate)
                {
                    _initialized = true;
                    ScheduleDrain();
                }
                while (true)
                {
                    lock (Gate) { if (_stopping) break; }
                    gtk_main();
                    // Photino.Native connects each parentless window's destroy
                    // event to gtk_main_quit. A client close ends this iteration,
                    // not the host. Remaining windows and queued GLib sources
                    // continue on the same owner thread in the next iteration.
                }
            }
            catch (Exception ex)
            {
                lock (Gate) { _failure = ex; }
                Trace.WriteLine("[Photino] UI loop failed: " + ex);
            }
            finally
            {
                WorkItem[] abandoned;
                uint source;
                Exception error;
                lock (Gate)
                {
                    _initialized = false;
                    _stopRequested = true;
                    _stopping = true;
                    source = _sourceId;
                    _sourceId = 0;
                    abandoned = Pending.ToArray();
                    Pending.Clear();
                    error = _failure ?? new ObjectDisposedException("Photino UI loop");
                }
                if (source != 0) g_source_remove(source);
                foreach (var item in abandoned) ReportFailure(item.Failed, error);
            }
        }

        private static int Drain(IntPtr unused)
        {
            // Bound one idle callback so a burst cannot starve native input.
            for (int i = 0; i < 32; i++)
            {
                WorkItem item;
                lock (Gate)
                {
                    if (Pending.Count == 0)
                    {
                        _sourceId = 0;
                        return 0; // GLib removes this source after returning.
                    }
                    item = Pending.Dequeue();
                }
                try { item.Action(); }
                catch (Exception ex) { ReportFailure(item.Failed, ex); }
            }
            return 1;
        }

        private static void ReportFailure(Action<Exception> failed, Exception error)
        {
            try
            {
                if (failed != null) failed(error);
                else Trace.WriteLine("[Photino] queued action failed: " + error);
            }
            catch (Exception ex) { Trace.WriteLine("[Photino] failure callback: " + ex); }
        }

        /// <summary>Called after closing client windows. Pending work finishes before the loop stops.</summary>
        public static bool Shutdown(int timeoutMs = 5000)
        {
            Thread owner;
            lock (Gate)
            {
                owner = _thread;
                if (owner == null) return true;
                if (!_stopRequested)
                {
                    _stopRequested = true;
                    Pending.Enqueue(new WorkItem { Action = () =>
                    {
                        lock (Gate) { _stopping = true; }
                        gtk_main_quit();
                    } });
                    if (_initialized) ScheduleDrain();
                }
            }
            return Thread.CurrentThread == owner || owner.Join(timeoutMs);
        }
    }
}
#endif
