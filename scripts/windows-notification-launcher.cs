using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

internal static class NotificationLauncher
{
    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(int processId);

    // Built as a Windows GUI executable so ShellExecute never opens a console.
    private static int Main(string[] args)
    {
        if (args.Length != 1 || !Regex.IsMatch(args[0], @"\Aherdr-agent-notification://open/[a-f0-9]{32}\z"))
            return 2;

        string opener = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "windows-notification-target.ps1");
        string powershell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
        var start = new ProcessStartInfo {
            FileName = powershell,
            Arguments = "-NoProfile -NonInteractive -File \"" + opener + "\" -Uri " + args[0],
            UseShellExecute = false,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden
        };
        try
        {
            using (Process child = Process.Start(start))
            {
                // Pass on the foreground permission associated with the user's click.
                AllowSetForegroundWindow(child.Id);
            }
            return 0;
        }
        catch (Win32Exception) { return 1; }
    }
}
