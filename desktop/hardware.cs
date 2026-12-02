using System;
using System.Runtime.InteropServices;
using System.Diagnostics;
using DofusFarm;

namespace DofusFarm.Hardware
{
    public class HardwareSpecs
    {
        public string CpuName = "Unknown CPU";
        public int PhysicalCores = Math.Max(1, Environment.ProcessorCount / 2);
        public int LogicalThreads = Math.Max(1, Environment.ProcessorCount);
        public double HostRamGB = 8.0;
        public double FreeRamGB = 4.0;
        public string GpuName = "Unknown GPU";
        public string GpuDriver = "Unknown";
        public string Recommendation = "";

        public static HardwareSpecs Detect()
        {
            HardwareSpecs specs = new HardwareSpecs();

            // --- CPU: logical threads ---
            specs.LogicalThreads = Math.Max(1, Environment.ProcessorCount);

#if WINDOWS
            specs.PhysicalCores = Math.Max(1, CountPhysicalCores());

            try
            {
                string cName = AppConfig.Current.Get("CpuName", "").Trim();
                if (cName.Length > 0) specs.CpuName = cName;
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] HardwareSpecs.Detect: " + ex.Message); }

            try
            {
                MEMORYSTATUSEX mem = new MEMORYSTATUSEX();
                mem.dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
                if (GlobalMemoryStatusEx(mem))
                {
                    if (mem.ullTotalPhys > 0)
                        specs.HostRamGB = Math.Round(mem.ullTotalPhys / (1024.0 * 1024.0 * 1024.0), 1);
                    if (mem.ullAvailPhys > 0)
                        specs.FreeRamGB = Math.Round(mem.ullAvailPhys / (1024.0 * 1024.0 * 1024.0), 1);
                }
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] HardwareSpecs.Detect: " + ex.Message); }

            try
            {
                string gpuName = AppConfig.Current.Get("GpuName", "").Trim();
                string gpuDriver = AppConfig.Current.Get("GpuDriver", "").Trim();
                if (gpuName.Length > 0) specs.GpuName = gpuName;
                if (gpuDriver.Length > 0) specs.GpuDriver = gpuDriver;
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] HardwareSpecs.Detect: " + ex.Message); }
#else
            specs.PhysicalCores = Math.Max(1, CountPhysicalCoresLinux());
            DetectLinuxCpuName(specs);
            DetectLinuxMemory(specs);
#endif

            if (specs.HostRamGB <= 8.5)
            {
                specs.Recommendation = string.Format(
                    "Host has {0} GB RAM & {1} threads. Recommended: 4x Farm @ 1024 MB RAM / 1 Core per instance.",
                    specs.HostRamGB, specs.LogicalThreads);
            }
            else if (specs.HostRamGB <= 16.5)
            {
                specs.Recommendation = string.Format(
                    "Host has {0} GB RAM & {1} threads. Capable of 4-8 instances @ 1024-2048 MB RAM, or 1 Single-Instance Power Mode @ 12 GB RAM / 6 Cores.",
                    specs.HostRamGB, specs.LogicalThreads);
            }
            else
            {
                specs.Recommendation = string.Format(
                    "High-end workstation: {0} GB RAM & {1} threads. Supports up to 16 GB RAM / 8 Cores per instance.",
                    specs.HostRamGB, specs.LogicalThreads);
            }

            return specs;
        }

#if LINUX
        private static int CountPhysicalCoresLinux()
        {
            try
            {
                if (!System.IO.File.Exists("/proc/cpuinfo"))
                    return Math.Max(1, Environment.ProcessorCount / 2);
                var coreIds = new System.Collections.Generic.HashSet<string>();
                foreach (string line in System.IO.File.ReadAllLines("/proc/cpuinfo"))
                {
                    if (line.StartsWith("cpu cores", StringComparison.OrdinalIgnoreCase))
                    {
                        var parts = line.Split(new[] { ':' }, 2);
                        if (parts.Length == 2 && int.TryParse(parts[1].Trim(), out int c))
                            return Math.Max(1, c);
                    }
                    else if (line.StartsWith("core id", StringComparison.OrdinalIgnoreCase))
                    {
                        var parts = line.Split(new[] { ':' }, 2);
                        if (parts.Length == 2)
                            coreIds.Add(parts[1].Trim());
                    }
                }
                if (coreIds.Count > 0) return coreIds.Count;
                return Math.Max(1, Environment.ProcessorCount / 2);
            }
            catch
            {
                return Math.Max(1, Environment.ProcessorCount / 2);
            }
        }

        private static void DetectLinuxCpuName(HardwareSpecs specs)
        {
            try
            {
                if (!System.IO.File.Exists("/proc/cpuinfo")) return;
                foreach (string line in System.IO.File.ReadAllLines("/proc/cpuinfo"))
                {
                    if (line.StartsWith("model name", StringComparison.OrdinalIgnoreCase))
                    {
                        var parts = line.Split(new[] { ':' }, 2);
                        if (parts.Length == 2)
                        {
                            string name = parts[1].Trim();
                            if (name.Length > 0) specs.CpuName = name;
                            return;
                        }
                    }
                }
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] hardware cpu probe: " + ex.Message); }
        }

        private static void DetectLinuxMemory(HardwareSpecs specs)
        {
            try
            {
                if (!System.IO.File.Exists("/proc/meminfo")) return;
                long totalKb = 0, availKb = 0;
                foreach (string line in System.IO.File.ReadAllLines("/proc/meminfo"))
                {
                    if (line.StartsWith("MemTotal:", StringComparison.OrdinalIgnoreCase))
                    {
                        var parts = line.Split(new[] { ' ', '\t' }, System.StringSplitOptions.RemoveEmptyEntries);
                        if (parts.Length >= 2 && long.TryParse(parts[1], out totalKb))
                            specs.HostRamGB = Math.Round(totalKb / (1024.0 * 1024.0), 1);
                    }
                    else if (line.StartsWith("MemAvailable:", StringComparison.OrdinalIgnoreCase))
                    {
                        var parts = line.Split(new[] { ' ', '\t' }, System.StringSplitOptions.RemoveEmptyEntries);
                        if (parts.Length >= 2 && long.TryParse(parts[1], out availKb))
                            specs.FreeRamGB = Math.Round(availKb / (1024.0 * 1024.0), 1);
                    }
                }
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] hardware memory probe: " + ex.Message); }
        }
#endif

        // Counts physical (HT-ignoring) cores via GetLogicalProcessorInformationEx first: the
        // legacy single-group API below fails outright on machines with >64 logical processors
        // (big farm servers), where ProcessorCount/2 was a wrong guess rather than a count.
        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool GetLogicalProcessorInformationEx(int relationshipType, IntPtr buffer, ref int returnedLength);

        internal static int CountPhysicalCoresEx()
        {
#if WINDOWS
            int len = 0;
            GetLogicalProcessorInformationEx(0, IntPtr.Zero, ref len);
            if (len <= 0) return 0;

            IntPtr buf = Marshal.AllocHGlobal(len);
            try
            {
                if (!GetLogicalProcessorInformationEx(0, buf, ref len)) return 0;
                int cores = 0, offset = 0;
                while (offset < len)
                {
                    int relationship = Marshal.ReadInt32(buf, offset);
                    int size = Marshal.ReadInt32(buf, offset + 4);
                    if (size <= 0) break;
                    if (relationship == 0) cores++; // RelationProcessorCore
                    offset += size;
                }
                return cores;
            }
            finally { Marshal.FreeHGlobal(buf); }
#else
            return CountPhysicalCoresLinux();
#endif
        }

        private static int CountPhysicalCores()
        {
#if WINDOWS
            try
            {
                int ex = CountPhysicalCoresEx();
                if (ex > 0) return ex;
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] HardwareSpecs.CountPhysicalCores: " + ex.Message); }

            IntPtr buffer = IntPtr.Zero;
            try
            {
                uint len = 0;
                GetLogicalProcessorInformation(IntPtr.Zero, ref len);
                if (len == 0) return Math.Max(1, Environment.ProcessorCount / 2);

                buffer = Marshal.AllocHGlobal((int)len);
                if (!GetLogicalProcessorInformation(buffer, ref len))
                    return Math.Max(1, Environment.ProcessorCount / 2);

                int stride = Marshal.SizeOf(typeof(SYSTEM_LOGICAL_PROCESSOR_INFORMATION));
                int cores = 0;
                long limit = (long)len - stride;
                for (long off = 0; off <= limit; off += stride)
                {
                    SYSTEM_LOGICAL_PROCESSOR_INFORMATION info =
                        (SYSTEM_LOGICAL_PROCESSOR_INFORMATION)Marshal.PtrToStructure(
                            new IntPtr((long)buffer + off),
                            typeof(SYSTEM_LOGICAL_PROCESSOR_INFORMATION));
                    if (info.Relationship == 0) cores++; // RelationProcessorCore
                }
                return Math.Max(1, cores);
            }
            catch
            {
                return Math.Max(1, Environment.ProcessorCount / 2);
            }
            finally
            {
                if (buffer != IntPtr.Zero) Marshal.FreeHGlobal(buffer);
            }
#else
            return CountPhysicalCoresLinux();
#endif
        }

#if WINDOWS
        #region Native interop (replaces System.Management / WMI)

        [StructLayout(LayoutKind.Sequential)]
        private struct SYSTEM_LOGICAL_PROCESSOR_INFORMATION
        {
            public IntPtr ProcessorMask;
            public int Relationship;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 16)]
            public byte[] Extra;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetLogicalProcessorInformation(IntPtr Buffer, ref uint ReturnLength);

        [StructLayout(LayoutKind.Sequential)]
        private class MEMORYSTATUSEX
        {
            public uint dwLength;
            public uint dwMemoryLoad;
            public ulong ullTotalPhys;
            public ulong ullAvailPhys;
            public ulong ullTotalPageFile;
            public ulong ullAvailPageFile;
            public ulong ullTotalVirtual;
            public ulong ullAvailVirtual;
            public ulong ullAvailExtendedVirtual;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GlobalMemoryStatusEx([In, Out] MEMORYSTATUSEX lpBuffer);

        #endregion
#endif
    }
}
