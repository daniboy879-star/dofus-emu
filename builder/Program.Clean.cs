using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;

namespace DofusBuild
{
    partial class Program
    {
        static void PreBuildClean(string repoRoot)
        {
            // 1. Terminate any running instances so Roslyn compiler can write to binaries without locks
            foreach (string name in new[] { "DofusFarm", "dofus-net-proxy", "setup", "uninstall" })
            {
                try
                {
                    foreach (Process p in Process.GetProcessesByName(name))
                    {
                        using (p)
                        {
                            try { p.Kill(); p.WaitForExit(3000); } catch { }
                        }
                    }
                }
                catch { }
            }

            // 2. Clean up any stale hidden Roslyn compiler temporary files (*_DofusFarm.exe, etc.)
            try
            {
                foreach (string file in Directory.GetFiles(repoRoot, "*_DofusFarm.exe"))
                {
                    try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
                foreach (string file in Directory.GetFiles(repoRoot, "*_setup.exe"))
                {
                    try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
                foreach (string file in Directory.GetFiles(repoRoot, "*_uninstall.exe"))
                {
                    try { File.SetAttributes(file, FileAttributes.Normal); File.Delete(file); } catch { }
                }
            }
            catch { }
        }
    }
}
