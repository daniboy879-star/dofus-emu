// uithread.cs - the one place that knows which thread owns the UI.

using System;
using System.Threading;
using System.Diagnostics;
#if WINDOWS
using System.Windows.Forms;
#endif

namespace DofusFarm.UI
{
    public static class UiThread
    {
        private static SynchronizationContext _context;
        private static int _uiThreadId;
#if WINDOWS
        private static Form _main;
#endif
        private static volatile bool _captured;

        /// <summary>Call on the UI thread after its backend initializes, before creating the main form.</summary>
        public static void Capture()
        {
#if MAJORSILENCE_FORMS
            if (SynchronizationContext.Current == null ||
                !Majorsilence.Forms.Backends.Platform.Backend.CheckAccess())
                throw new InvalidOperationException("Initialize the UI backend on its owning thread before capturing UiThread.");
#endif
            _uiThreadId = Thread.CurrentThread.ManagedThreadId;
            _context = SynchronizationContext.Current;
#if WINDOWS
            if (_context == null)
            {
                try { _context = new WindowsFormsSynchronizationContext(); } catch (Exception ex) { Debug.WriteLine("[WARN] UiThread.Capture: " + ex.Message); }
            }
#endif
            UiDispatcher.Instance.Start();
            _captured = true;
        }

#if WINDOWS
        public static void SetMainForm(Form form)
        {
            _main = form;
        }
#endif

        public static bool OnUiThread
        {
            get
            {
                // Primary: managed thread ID captured at startup. This is the same truth
                // UiDispatcher uses, so both agree on MAJORSILENCE_FORMS/Avalonia.
                if (_uiThreadId != 0 && Thread.CurrentThread.ManagedThreadId == _uiThreadId) return true;
                if (UiDispatcher.Instance.OnUiThread) return true;
#if WINDOWS
                if (_main != null && _main.IsHandleCreated) return !_main.InvokeRequired;
#endif
                return _context != null && SynchronizationContext.Current == _context;
            }
        }

        /// <summary>Run on the UI thread. Executes inline when already there.</summary>
        public static void Post(Action action)
        {
            if (action == null) return;

            if (OnUiThread)
            {
                action();
                return;
            }

            if (_captured)
            {
                UiDispatcher.Instance.Post(action);
                return;
            }

            if (_context != null)
            {
                _context.Post(delegate { action(); }, null);
                return;
            }

#if WINDOWS
            if (_main != null && _main.IsHandleCreated)
            {
                try { _main.BeginInvoke(action); return; } catch (Exception ex) { Debug.WriteLine("[WARN] UiThread.Post: " + ex.Message); }
            }
#endif
#if MAJORSILENCE_FORMS
            // Early bridge callbacks may arrive before the GUI initializes.
            // Keep them queued; a producer must not become the UI owner or run
            // a future control update on its own thread.
            UiDispatcher.Instance.Post(action);
#else
            action();
#endif
        }

        /// <summary>Run on the UI thread and wait. Only for short, non-nested work.</summary>
        public static void Send(Action action)
        {
            if (action == null) return;
            if (OnUiThread) { action(); return; }
            if (_captured)
            {
                UiDispatcher.Instance.Send(action);
                return;
            }
#if WINDOWS
            if (_main != null && _main.IsHandleCreated)
            {
                try { _main.Invoke(action); return; } catch (Exception ex) { Debug.WriteLine("[WARN] UiThread.Send: " + ex.Message); }
            }
#endif
#if MAJORSILENCE_FORMS
            throw new InvalidOperationException("Capture the initialized UI before sending synchronous UI work.");
#else
            Post(action);
#endif
        }

        /// <summary>Run on the UI thread. Inline if already there. Synchronous for callers that need the result before continuing.</summary>
        public static void SafeInvoke(Action action)
        {
            if (action == null) return;
            if (OnUiThread) { action(); return; }
            if (_captured) { UiDispatcher.Instance.Send(action); return; }
#if WINDOWS
            if (_main != null && _main.IsHandleCreated)
            {
                try { _main.Invoke(action); return; } catch (Exception ex) { Debug.WriteLine("[WARN] UiThread.SafeInvoke: " + ex.Message); }
            }
#endif
#if MAJORSILENCE_FORMS
            throw new InvalidOperationException("Capture the initialized UI before invoking synchronous UI work.");
#else
            action();
#endif
        }

        /// <summary>Run on the UI thread and return a value. Inline if already there.</summary>
        public static T SafeInvoke<T>(Func<T> func)
        {
            if (func == null) return default(T);
            if (OnUiThread) return func();
            T result = default(T);
            SafeInvoke(delegate { result = func(); });
            return result;
        }

        /// <summary>Queue on the UI thread. Always async/deferred; safe to call from any thread.</summary>
        public static void SafeBeginInvoke(Action action)
        {
            if (action == null) return;
            if (_captured) { UiDispatcher.Instance.Post(action); return; }
            Post(action);
        }

        public static string Apartment()
        {
            try { return Thread.CurrentThread.GetApartmentState().ToString(); }
            catch { Debug.WriteLine("[WARN] uithread: GetApartmentState"); return "unknown"; }
        }
    }
}
