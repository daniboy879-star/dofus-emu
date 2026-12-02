using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
#if WINDOWS
using Microsoft.Win32;
using System.Reflection;
#endif
using DofusFarm;

namespace DofusFarm.Native
{
    /// <summary>Thin platform seam so the shared engine compiles on Linux.</summary>
    public interface IPlatformHost
    {
        /// <summary>Find a device window owned by a process. Zero when none / not applicable.</summary>
        IntPtr FindDeviceWindow(int pid);
        /// <summary>Make a device window interactive. No-op when not applicable.</summary>
        void EnsureDeviceWindowInteractive(IntPtr hWnd);
        /// <summary>Restore and foreground a window. No-op when not applicable.</summary>
        void FocusWindow(IntPtr hWnd);
        /// <summary>Create a hard link; fall back to copy when the FS or OS does not support it.</summary>
        bool CreateHardLink(string dst, string src);
        /// <summary>PIDs of running processes by name.</summary>
        IEnumerable<int> GetProcessIdsByName(string name);
        /// <summary>Child PIDs of a process (toolhelp on Windows, empty/best-effort on Linux).</summary>
        IEnumerable<int> GetChildProcesses(int parentPid);
        /// <summary>Config read. Backed by AppConfig (JSON file) on both Windows and Linux.</summary>
        object ConfigGetValue(string key, object defaultValue);
        /// <summary>Config write. Backed by AppConfig (JSON file) on both Windows and Linux.</summary>
        void ConfigSetValue(string key, object value);
        /// <summary>Video controller names (GPU detection). Empty on Linux.</summary>
        IList<string> GetVideoControllerNames();
        /// <summary>Total physical memory in MB. 0 when unavailable.</summary>
        long GetTotalPhysicalMemoryMb();
        /// <summary>Enumerate WMI-style processes. No-op on platforms without WMI.</summary>
        void QueryWmiProcesses(string whereClause, Action<int, string> onProc);
        /// <summary>Tile/focus instance windows. No-op on Linux (Photino windows self-manage).</summary>
        void ApplyFarmLayout(IList<int> pids, bool edgeToEdge);
        /// <summary>Cascade instance windows. No-op on Linux.</summary>
        void ApplyCascadeLayout(IList<int> pids);
    }

    public static class Platform
    {
        public static IPlatformHost Host { get; private set; }

        public static void SetHost(IPlatformHost host)
        {
            Host = host ?? throw new ArgumentNullException(nameof(host));
        }
    }

#if WINDOWS
    /// <summary>Windows implementation backed by Win32 API.</summary>
    public sealed class WindowsPlatformHost : IPlatformHost
    {
        public IntPtr FindDeviceWindow(int pid) => Win32.FindDeviceWindow(pid);

        public void EnsureDeviceWindowInteractive(IntPtr hWnd)
        {
            try { Win32.EnsureDeviceWindowInteractive(hWnd); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform EnsureDeviceWindowInteractive: " + ex.Message); }
        }

        public void FocusWindow(IntPtr hWnd)
        {
            try
            {
                if (hWnd == IntPtr.Zero) return;
                Win32.ShowWindow(hWnd, Win32.SW_RESTORE);
                Win32.SetForegroundWindow(hWnd);
                Win32.EnsureDeviceWindowInteractive(hWnd);
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] Platform FocusWindow: " + ex.Message); }
        }

        public bool CreateHardLink(string dst, string src) => Win32.CreateHardLink(dst, src, IntPtr.Zero);

        public IEnumerable<int> GetProcessIdsByName(string name)
        {
            foreach (var p in Process.GetProcessesByName(name))
            {
                try { yield return p.Id; } finally { p.Dispose(); }
            }
        }

        public IEnumerable<int> GetChildProcesses(int parentPid)
        {
            foreach (int pid in Win32.GetProcessTree(parentPid))
                if (pid != parentPid) yield return pid;
        }

        public object ConfigGetValue(string key, object defaultValue)
        {
            try { return AppConfig.Current.Get(key, defaultValue?.ToString()); } catch { return defaultValue; }
        }

        public void ConfigSetValue(string key, object value)
        {
            try { AppConfig.Current.Set(key, value?.ToString()); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform ConfigSetValue: " + ex.Message); }
        }

        private static object GetProp(object obj, string name)
        {
            try { return obj.GetType().GetProperty(name).GetValue(obj, null); } catch { return null; }
        }

        private static void QueryWmi(string query, int timeoutSec, Action<object> onObject)
        {
            Type searcherType = Type.GetType("System.Management.ManagementObjectSearcher, System.Management", false);
            if (searcherType == null) return;
            IDisposable searcher = null;
            try
            {
                object instance = Activator.CreateInstance(searcherType, query);
                searcher = instance as IDisposable;
                object options = searcherType.GetProperty("Options").GetValue(instance, null);
                if (options != null)
                    options.GetType().GetProperty("Timeout").SetValue(options, TimeSpan.FromSeconds(timeoutSec), null);
                var collection = searcherType.GetMethod("Get", Type.EmptyTypes).Invoke(instance, null) as System.Collections.IEnumerable;
                if (collection == null) return;
                foreach (object raw in collection)
                {
                    try { onObject(raw); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform query object: " + ex.Message); }
                }
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] WindowsPlatformHost.QueryWmi: " + ex.Message); }
            finally { if (searcher != null) searcher.Dispose(); }
        }

        public IList<string> GetVideoControllerNames()
        {
            try
            {
                var names = new List<string>();
                QueryWmi("SELECT Name FROM Win32_VideoController", 5, mo => {
                    try { names.Add((GetProp(mo, "Name") ?? "").ToString()); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform video controller names: " + ex.Message); }
                });
                return names;
            }
            catch { return new List<string>(); }
        }

        public long GetTotalPhysicalMemoryMb()
        {
            long bytes = 0;
            try
            {
                QueryWmi("SELECT TotalPhysicalMemory FROM Win32_ComputerSystem", 4, mo => {
                    try { long v; if (long.TryParse((GetProp(mo, "TotalPhysicalMemory") ?? "0").ToString(), out v)) bytes = v; } catch (Exception ex) { Debug.WriteLine("[WARN] Platform memory parse: " + ex.Message); }
                });
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] Platform GetTotalPhysicalMemoryMb: " + ex.Message); }
            return bytes > 0 ? bytes / (1024 * 1024) : 0;
        }

        public void QueryWmiProcesses(string whereClause, Action<int, string> onProc)
        {
            QueryWmi("SELECT ProcessId, CommandLine FROM Win32_Process WHERE " + whereClause, 2, raw => {
                try { onProc(Convert.ToInt32(raw.GetType().GetProperty("ProcessId").GetValue(raw, null)), (raw.GetType().GetProperty("CommandLine").GetValue(raw, null) ?? "").ToString()); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform QueryWmiProcesses: " + ex.Message); }
            });
        }

        public void ApplyFarmLayout(IList<int> pids, bool edgeToEdge)
        {
            try { Win32.ApplyFarmLayout(pids, edgeToEdge); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform ApplyFarmLayout: " + ex.Message); }
        }

        public void ApplyCascadeLayout(IList<int> pids)
        {
            try { Win32.ApplyCascadeLayout(pids); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform ApplyCascadeLayout: " + ex.Message); }
        }
    }
#endif

#if LINUX
    /// <summary>Linux implementation: no-op window/WMI, cross-platform file ops.</summary>
    public sealed class LinuxPlatformHost : IPlatformHost
    {
        public IntPtr FindDeviceWindow(int pid) => IntPtr.Zero;

        public void EnsureDeviceWindowInteractive(IntPtr hWnd) { }

        public void FocusWindow(IntPtr hWnd) { }

        public bool CreateHardLink(string dst, string src)
        {
            try
            {
                File.Copy(src, dst, true);
                return true;
            }
            catch { return false; }
        }

        public IEnumerable<int> GetProcessIdsByName(string name)
        {
            foreach (var p in Process.GetProcessesByName(name))
            {
                try { yield return p.Id; } finally { p.Dispose(); }
            }
        }

        public IEnumerable<int> GetChildProcesses(int parentPid) { yield break; }

        public object ConfigGetValue(string key, object defaultValue)
        {
            try { return AppConfig.Current.Get(key, defaultValue?.ToString()); } catch { return defaultValue; }
        }

        public void ConfigSetValue(string key, object value)
        {
            try { AppConfig.Current.Set(key, value?.ToString()); } catch (Exception ex) { Debug.WriteLine("[WARN] Platform ConfigSetValue: " + ex.Message); }
        }

        public IList<string> GetVideoControllerNames() { return new List<string>(); }

        public long GetTotalPhysicalMemoryMb()
        {
            try
            {
                if (File.Exists("/proc/meminfo"))
                {
                    foreach (string line in File.ReadAllLines("/proc/meminfo"))
                    {
                        if (line.StartsWith("MemTotal:"))
                        {
                            var parts = line.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
                            if (parts.Length >= 2 && long.TryParse(parts[1], out long kb))
                                return kb / 1024;
                        }
                    }
                }
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] Platform GetFreeMemoryMb: " + ex.Message); }
            return 0;
        }

        public void QueryWmiProcesses(string whereClause, Action<int, string> onProc) { }

        public void ApplyFarmLayout(IList<int> pids, bool edgeToEdge) { }

        public void ApplyCascadeLayout(IList<int> pids) { }
    }
#endif
}
