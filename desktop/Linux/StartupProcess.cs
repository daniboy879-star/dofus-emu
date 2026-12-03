using System;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;

namespace DofusFarm
{
    internal sealed class StartupProcessResult
    {
        public int ExitCode { get; init; }
        public bool TimedOut { get; init; }
        public string Output { get; init; } = "";
        public string Error { get; init; } = "";
    }

    internal static class StartupProcess
    {
        internal static async Task<StartupProcessResult> RunAsync(ProcessStartInfo startInfo, int timeoutMs)
        {
            if (timeoutMs <= 0) throw new ArgumentOutOfRangeException(nameof(timeoutMs));
            startInfo.UseShellExecute = false;
            startInfo.RedirectStandardOutput = true;
            startInfo.RedirectStandardError = true;
            startInfo.CreateNoWindow = true;

            using var process = Process.Start(startInfo)
                ?? throw new InvalidOperationException("Could not start " + startInfo.FileName);
            using var deadline = new CancellationTokenSource(timeoutMs);
            var output = process.StandardOutput.ReadToEndAsync(deadline.Token);
            var error = process.StandardError.ReadToEndAsync(deadline.Token);
            var exited = process.WaitForExitAsync(deadline.Token);
            var completion = Task.WhenAll(output, error, exited);
            try
            {
                // Include both redirected streams in the deadline. Waiting for the
                // process only after synchronous reads cannot bound a stalled child.
                await completion.WaitAsync(deadline.Token).ConfigureAwait(false);
                return new StartupProcessResult
                {
                    ExitCode = process.ExitCode,
                    Output = await output.ConfigureAwait(false),
                    Error = await error.ConfigureAwait(false)
                };
            }
            catch (OperationCanceledException) when (deadline.IsCancellationRequested)
            {
                try { process.Kill(entireProcessTree: true); }
                catch (InvalidOperationException ex) { Debug.WriteLine("[SYNC] child already exited: " + ex.Message); }
                catch (Exception ex) { Debug.WriteLine("[SYNC] child cleanup: " + ex.Message); }
                // Observe a possible stream fault caused by disposing a timed-out
                // process; never wait without a deadline while recovering startup.
                _ = completion.ContinueWith(t => { _ = t.Exception; },
                    CancellationToken.None, TaskContinuationOptions.OnlyOnFaulted,
                    TaskScheduler.Default);
                return new StartupProcessResult { ExitCode = -1, TimedOut = true };
            }
        }
    }
}
