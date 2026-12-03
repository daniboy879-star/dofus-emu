using System.Diagnostics;
using System.Reflection;
using DofusFarm;

if (args.Length > 0 && args[0] == "--write-both-pipes")
{
    var stdout = Task.Run(() =>
    {
        string chunk = new('o', 8192);
        for (int i = 0; i < 128; i++) Console.Out.Write(chunk);
    });
    var stderr = Task.Run(() =>
    {
        string chunk = new('e', 8192);
        for (int i = 0; i < 128; i++) Console.Error.Write(chunk);
    });
    await Task.WhenAll(stdout, stderr);
    return 7;
}
if (args.Length > 0 && args[0] == "--hold-pipes-open")
{
    Console.WriteLine("child started");
    Console.Error.WriteLine("stderr remains open too");
    await Task.Delay(TimeSpan.FromSeconds(30));
    return 0;
}

ProcessStartInfo Child(string mode)
{
    var info = new ProcessStartInfo(Environment.ProcessPath!);
    if (Path.GetFileNameWithoutExtension(info.FileName).Equals("dotnet", StringComparison.OrdinalIgnoreCase))
        info.ArgumentList.Add(Assembly.GetExecutingAssembly().Location);
    info.ArgumentList.Add(mode);
    return info;
}

var complete = await StartupProcess.RunAsync(Child("--write-both-pipes"), 15000);
if (complete.TimedOut || complete.ExitCode != 7
    || complete.Output != new string('o', 128 * 8192)
    || complete.Error != new string('e', 128 * 8192))
    throw new Exception("Both redirected streams and the real exit code must survive a full pipe buffer.");
Console.WriteLine("PASS concurrent stdout/stderr capture and exit code");

var clock = Stopwatch.StartNew();
var stalled = await StartupProcess.RunAsync(Child("--hold-pipes-open"), 500);
if (!stalled.TimedOut || stalled.ExitCode != -1 || clock.Elapsed > TimeSpan.FromSeconds(10))
    throw new Exception("The deadline must bound stream reads as well as process exit.");
Console.WriteLine("PASS a stalled child cannot hold startup past its deadline");
return 0;
