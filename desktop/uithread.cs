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
#if WINDOWS
        private static Form _main;
#endif
        private static bool _captured;

        /// <summary>Call once, on the UI thread, immediately before Application.Run.</summary>
        public static void Capture()
        {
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
            action();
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
            Post(action);
        }

        public static string Apartment()
        {
            try { return Thread.CurrentThread.GetApartmentState().ToString(); }
            catch { Debug.WriteLine("[WARN] uithread: GetApartmentState"); return "unknown"; }
        }
    }
}
