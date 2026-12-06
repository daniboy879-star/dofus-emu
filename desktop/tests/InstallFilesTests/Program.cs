using System;
using System.IO;
using DofusFarm.Installation;

static class Tests
{
    static void Check(bool test, string message)
    {
        if (!test) throw new Exception(message);
    }

    static void Write(string root, string name, string value)
    {
        string p = Path.Combine(root, name);
        Directory.CreateDirectory(Path.GetDirectoryName(p));
        File.WriteAllText(p, value);
    }

    static string Image(string root, string version)
    {
        string image = InstallFiles.NewImage(root);
        Write(image, "app.dll", version);
        Write(image, "config.ini", "default-" + version);
        Write(image, "data/nested/base.json", version);
        return image;
    }

    static void Main()
    {
        string temp = Directory.CreateTempSubdirectory("DofusFarm-install-test-").FullName;
        try
        {
            string shared = Path.Combine(temp, "Shared");
            Write(shared, "personal.txt", "original");
            Write(shared, "dofus-network/data/learned_memory.json", "owner learning");
            Check(!InstallFiles.Remove(shared), "Legacy removal must preserve an unowned folder.");
            string oldApp = Path.Combine(temp, "OlderRelease");
            Write(oldApp, "DofusFarm.exe", "legacy binary");
            Write(oldApp, "local-model.bin", "private model");
            string migrated = InstallFiles.SelectTarget(oldApp, oldApp);
            Check(Path.GetDirectoryName(migrated) == temp && migrated != oldApp,
                  "An old recursive uninstaller must not contain the managed upgrade.");
            InstallFiles.Activate(migrated, Image(migrated, "2"));
            InstallFiles.Remove(migrated);
            Check(File.ReadAllText(Path.Combine(oldApp, "local-model.bin")) == "private model", "Legacy data was touched.");
            Check(!Directory.Exists(migrated), "Unmodified managed files should be fully removed.");

            string root = InstallFiles.SelectTarget(shared);
            Check(root != shared, "The legacy folder must not become owned.");
            string executable = Path.Combine(root, "DofusFarm.exe");
            string foreignExecutable = Path.Combine(oldApp, "DofusFarm.exe");
            Check(InstallFiles.IsProtocolCommandFor("\"" + executable.ToUpperInvariant() + "\" \"%1\"", executable),
                  "The registered command for this installation was not recognised.");
            Check(!InstallFiles.IsProtocolCommandFor("\"" + foreignExecutable + "\" \"%1\"", executable),
                  "A protocol registered by another installation was claimed.");
            Check(!InstallFiles.IsProtocolCommandFor("\"" + executable + ".old\" \"%1\"", executable)
                  && !InstallFiles.IsProtocolCommandFor(null, executable),
                  "A missing handler or similar executable was claimed.");
            InstallFiles.Activate(root, Image(root, "1"));
            Check(File.ReadAllText(Path.Combine(shared, "personal.txt")) == "original", "Pre-install content changed.");

            Write(root, "config.ini", "owner settings");
            Write(root, "user/notes.txt", "hello");
            string model = "learned/models/weights.bin";
            Write(root, model, "local weights");
            Check(InstallFiles.SelectTarget(root) == root, "An update should retain its managed location.");
            InstallFiles.Activate(root, Image(root, "2"));
            Check(File.ReadAllText(Path.Combine(root, "app.dll")) == "2", "The new package was not activated.");
            Check(File.ReadAllText(Path.Combine(root, "config.ini")) == "owner settings", "Changed settings were overwritten.");
            Check(File.ReadAllText(Path.Combine(root, model)) == "local weights", "Learning was overwritten.");
            // Simulate an interruption between renaming the prior image and activating its replacement.
            Directory.Move(root, root + ".dofusfarm-previous");
            Check(InstallFiles.SelectTarget(root) == root && File.Exists(Path.Combine(root, model)), "Interrupted install did not recover.");

            // A link may point anywhere. The candidate must stop before following or deleting it.
            string incoming = Image(root, "3");
            string linked = Path.Combine(root, "linked");
            bool linkCreated = false;
            try { Directory.CreateSymbolicLink(linked, shared); linkCreated = true; }
            catch (UnauthorizedAccessException) when (OperatingSystem.IsWindows()) { }
            catch (IOException) when (OperatingSystem.IsWindows()) { }
            if (linkCreated)
            {
                bool refused = false;
                try { InstallFiles.Activate(root, incoming); } catch (IOException) { refused = true; }
                Check(refused && File.ReadAllText(Path.Combine(root, "app.dll")) == "2", "Linked install was touched.");
                Directory.Delete(linked);
            }

            string marker = Path.Combine(root, InstallFiles.ReceiptName);
            string valid = File.ReadAllText(marker);
            var forged = System.Text.Json.Nodes.JsonNode.Parse(valid);
            forged["Directories"].AsArray().Add("../Shared");
            File.WriteAllText(marker, forged.ToJsonString());
            bool rejected = false;
            try { InstallFiles.Remove(root); } catch (IOException) { rejected = true; }
            Check(rejected && File.Exists(Path.Combine(root, "app.dll")), "Invalid receipt caused a partial uninstall.");
            File.WriteAllText(marker, valid);

            Check(InstallFiles.Remove(root), "Managed uninstallation should succeed.");
            Check(!File.Exists(Path.Combine(root, "app.dll")), "An unchanged owned file survived removal.");
            Check(File.ReadAllText(Path.Combine(root, "user/notes.txt")) == "hello", "A personal file was deleted.");
            Check(File.ReadAllText(Path.Combine(root, model)) == "local weights", "Learning was deleted.");
            Check(File.ReadAllText(Path.Combine(root, "config.ini")) == "owner settings", "Settings were deleted.");
            Check(File.ReadAllText(Path.Combine(shared, "dofus-network/data/learned_memory.json")) == "owner learning", "Legacy learning was deleted.");

            bool refusedRoot = false;
            try { InstallFiles.SelectTarget(Path.GetPathRoot(temp)); } catch (IOException) { refusedRoot = true; }
            Check(refusedRoot, "Drive roots must be rejected.");
            Console.WriteLine("Install, update, crash recovery, ownership and uninstall checks passed.");
        }
        finally { Directory.Delete(temp, true); }
    }
}
