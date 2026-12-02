using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;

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
        /// <summary>Registry read. Returns defaultValue when the platform has no registry.</summary>
        object RegistryGetValue(string key, string valueName, object defaultValue);
        /// <summary>Registry write. No-op when the platform has no registry.</summary>
        void RegistrySetValue(string key, string valueName, object value);
        /// <summary>Video controller names (GPU detection). Empty on Linux.</summary>
        IList<string> GetVideoControllerNames();
        /// <summary>Total physical memory in MB. 0 when unavailable.</summary>
        long GetTotalPhysicalMemoryMb();
        /// <summary>Enumerate WMI-style processes. No-op on platforms without WMI.</summary>
        void QueryWmiProcesses(string whereClause, Action<int, string> onProc);
        /// <summary>Tile/focus instance windows. No-op on Linux (Photino windows self-manage).</summary>
        void ApplyFarmLayout(IList<int> pids, bool edgeToEdge);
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
    using System.Diagnostics;
    using System.Management;
    using Microsoft.Win32;

    /// <summary>Windows implementation backed by Win32 API and the registry.</summary>
    public sealed class WindowsPlatformHost : IPlatformHost
    {
        public IntPtr FindDeviceWindow(int pid) => Win32.FindDeviceWindow(pid);

        public void EnsureDeviceWindowInteractive(IntPtr hWnd)
        {
            try { Win32.EnsureDeviceWindowInteractive(hWnd); } catch { }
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
            catch { }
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

        public object RegistryGetValue(string key, string valueName, object defaultValue)
        {
            try { return Registry.GetValue(key, valueName, defaultValue); } catch { return defaultValue; }
        }

        public void RegistrySetValue(string key, string valueName, object value)
        {
            try { Registry.SetValue(key, valueName, value); } catch { }
        }

        public IList<string> GetVideoControllerNames()
        {
            try
            {
                var names = new List<string>();
                var searcher = new ManagementObjectSearcher("SELECT Name FROM Win32_VideoController");
                foreach (var raw in searcher.Get())
                    names.Add((raw["Name"] ?? "").ToString());
                return names;
            }
            catch { return new List<string>(); }
        }

        public long GetTotalPhysicalMemoryMb()
        {
            try
            {
                var searcher = new ManagementObjectSearcher("SELECT TotalPhysicalMemory FROM Win32_ComputerSystem");
                foreach (var raw in searcher.Get())
                {
                    long v;
                    if (long.TryParse((raw["TotalPhysicalMemory"] ?? "0").ToString(), out v))
                        return v / (1024 * 1024);
                }
            }
            catch { }
            return 0;
        }

        public void QueryWmiProcesses(string whereClause, Action<int, string> onProc)
        {
            try
            {
                var searcher = new ManagementObjectSearcher("SELECT ProcessId, CommandLine FROM Win32_Process WHERE " + whereClause);
                searcher.Options.Timeout = TimeSpan.FromSeconds(2);
                foreach (var raw in searcher.Get())
                {
                    try { onProc(Convert.ToInt32(raw["ProcessId"]), (raw["CommandLine"] ?? "").ToString()); } catch { }
                }
            }
            catch { }
        }

        public void ApplyFarmLayout(IList<int> pids, bool edgeToEdge)
        {
            try { Win32.ApplyFarmLayout(pids, edgeToEdge); } catch { }
        }
    }
#endif

#if LINUX
    /// <summary>Linux implementation: no-op window/registry/WMI, cross-platform file ops.</summary>
    public sealed class LinuxPlatformHost : IPlatformHost
    {
        public IntPtr FindDeviceWindow(int pid) => IntPtr.Zero;

        public void EnsureDeviceWindowInteractive(IntPtr hWnd) { }

        public void FocusWindow(IntPtr hWnd) { }

        public bool CreateHardLink(string dst, string src)
        {
            try
            {
                if (File.Exists(dst)) File.Delete(dst);
                File.CreateHardLink(dst, src);
                return true;
            }
            catch
            {
                try { File.Copy(src, dst, true); return true; } catch { return false; }
            }
        }

        public IEnumerable<int> GetProcessIdsByName(string name)
        {
            foreach (var p in Process.GetProcessesByName(name))
            {
                try { yield return p.Id; } finally { p.Dispose(); }
            }
        }

        public IEnumerable<int> GetChildProcesses(int parentPid) { yield break; }

        public object RegistryGetValue(string key, string valueName, object defaultValue) => defaultValue;

        public void RegistrySetValue(string key, string valueName, object value) { }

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
            catch { }
            return 0;
        }

        public void QueryWmiProcesses(string whereClause, Action<int, string> onProc) { }

        public void ApplyFarmLayout(IList<int> pids, bool edgeToEdge) { }
    }
#endif
