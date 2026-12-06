using System;

using System.Collections.Generic;

using System.Diagnostics;

using System.Drawing;

using System.Drawing.Drawing2D;

using System.IO;

using System.IO.Compression;

using System.Reflection;

using System.Security.Cryptography;

using System.Text;

using System.Text.RegularExpressions;

using System.Threading;

using System.Windows.Forms;

using Microsoft.Win32;

using DofusFarm.Engine;

using DofusFarm.Hardware;

using DofusFarm.Native;



[assembly: AssemblyTitle("Dofus Touch Farm Setup")]

[assembly: AssemblyDescription("Dofus Touch Multi-Instance Virtualization Installer")]

[assembly: AssemblyCompany("Dofus Farm Project")]

[assembly: AssemblyProduct("Dofus Touch Farm Setup")]

[assembly: AssemblyCopyright("Copyright © 2026")]

[assembly: AssemblyFileVersion("2.4.0.0")]

[assembly: AssemblyVersion("2.4.0.0")]

namespace DofusStandaloneSetup
{
    static class Program

    {

        private static Mutex _singleInstanceMutex = null;



        private static string RegistryInstallPath(RegistryKey root, string subkey,
                                                  string value)
        {
            try
            {
                using (RegistryKey k = root.OpenSubKey(subkey))
                {
                    if (k != null)
                    {
                        string p = k.GetValue(value) as string;
                        if (!string.IsNullOrEmpty(p)
                            && (Directory.Exists(p)
                                || File.Exists(Path.Combine(p, "DofusFarm.exe"))))
                            return p;
                    }
                }
            }
            catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }
            return null;
        }

        internal static string RegisteredInstallPath()
        {
            return
                RegistryInstallPath(Registry.CurrentUser, @"Software\DofusFarm",
                                    "InstallPath")
                ?? RegistryInstallPath(
                    Registry.CurrentUser,
                    @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DofusTouchFarm",
                    "InstallLocation")
                ?? RegistryInstallPath(
                    Registry.LocalMachine,
                    @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DofusTouchFarm",
                    "InstallLocation");
        }

        public static string ResolveDefaultInstallPath()
        {
            string found = RegisteredInstallPath();
            if (found != null) return found;

            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                "Programs", "DofusFarm");

        }



        [STAThread]

        static void Main(string[] args)

        {

            Platform.SetHost(new WindowsPlatformHost());
            Application.EnableVisualStyles();

            Application.SetCompatibleTextRenderingDefault(false);



            bool createdNew;

            _singleInstanceMutex = new Mutex(true, @"Global\DofusFarmSetup_SingleInstance_Mutex_2026", out createdNew);

            if (!createdNew)

            {

                MessageBox.Show(

                    "The Dofus Touch Farm installer is already running.\n\nPlease wait for the active installation to complete.",

                    "Setup Already Running",

                    MessageBoxButtons.OK,

                    MessageBoxIcon.Information);

                return;

            }



            string tempStageDir = Path.Combine(Path.GetTempPath(), "DofusSetup_" + Guid.NewGuid().ToString("N"));

            bool isSilent = false;
            try

            {

                string targetPath = ResolveDefaultInstallPath();





                if (args != null)

                {

                    for (int i = 0; i < args.Length; i++)

                    {

                        string a = args[i];

                        if (a.Equals("/silent", StringComparison.OrdinalIgnoreCase) || a.Equals("-silent", StringComparison.OrdinalIgnoreCase) ||

                            a.Equals("/quiet", StringComparison.OrdinalIgnoreCase) || a.Equals("-quiet", StringComparison.OrdinalIgnoreCase))

                        {

                            isSilent = true;

                        }

                        else if ((a.Equals("/dir", StringComparison.OrdinalIgnoreCase) || a.Equals("-dir", StringComparison.OrdinalIgnoreCase) ||

                                  a.Equals("/path", StringComparison.OrdinalIgnoreCase) || a.Equals("-path", StringComparison.OrdinalIgnoreCase) ||

                                  a.Equals("/target", StringComparison.OrdinalIgnoreCase) || a.Equals("-target", StringComparison.OrdinalIgnoreCase) ||

                                  a.Equals("/installpath", StringComparison.OrdinalIgnoreCase) || a.Equals("-installpath", StringComparison.OrdinalIgnoreCase))

                                 && i + 1 < args.Length)

                        {

                            targetPath = args[++i].Trim('"');

                        }

                    }

                }



                if (isSilent)

                {

                    ManualResetEvent doneEvent = new ManualResetEvent(false);

                    Exception caughtEx = null;

                    InstallerEngine engine = new InstallerEngine(tempStageDir, targetPath);

                    engine.LaunchOnComplete = false;

                    engine.RunInstall(

                        delegate { doneEvent.Set(); },

                        delegate (Exception ex) { caughtEx = ex; doneEvent.Set(); }

                    );

                    doneEvent.WaitOne();

                    if (caughtEx != null) throw caughtEx;

                }

                else

                {

                    Application.Run(new InstallerForm(tempStageDir, targetPath));

                }

            }

            catch (Exception ex)

            {

                Environment.ExitCode = 1;
                if (isSilent) Console.Error.WriteLine(ex.Message);
                else MessageBox.Show("Setup Error: " + ex.Message, "Dofus Touch Farm Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);

            }

            finally

            {

                if (!string.IsNullOrEmpty(tempStageDir) && Directory.Exists(tempStageDir))

                {

                    try { Directory.Delete(tempStageDir, true); } catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }

                }

                if (_singleInstanceMutex != null)

                {

                    try { _singleInstanceMutex.ReleaseMutex(); } catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }

                    try { _singleInstanceMutex.Dispose(); } catch (Exception ex) { Debug.WriteLine("[WARN] installer: " + ex.Message); }

                    _singleInstanceMutex = null;

                }

            }

        }

    }
}
