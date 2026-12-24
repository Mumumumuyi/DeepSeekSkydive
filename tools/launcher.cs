// DeepSeek Skydive 小启动器（csc /target:winexe 编译成 dist\DeepSeekSkydive.exe）
// 作用：保持用户入口路径不变（dist\DeepSeekSkydive.exe），实际拉起 onedir 版
//       dist\DeepSeekSkydive-app\DeepSeekSkydive-app.exe（启动 ~2.5s，比 onefile 8s 解包快得多）。
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

class Launcher
{
    static string Quote(string s)
    {
        if (s.Length > 0 && s.IndexOfAny(new char[] { ' ', '\t', '"' }) < 0) return s;
        return "\"" + s.Replace("\"", "\\\"") + "\"";
    }

    static int Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string inner = Path.Combine(baseDir, "DeepSeekSkydive-app", "DeepSeekSkydive-app.exe");
        if (!File.Exists(inner))
        {
            inner = Path.Combine(baseDir, "dist", "DeepSeekSkydive-app", "DeepSeekSkydive-app.exe");
            if (!File.Exists(inner)) return 2;
        }
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo(inner);
            psi.WorkingDirectory = Path.GetDirectoryName(inner);
            if (args.Length > 0)
            {
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < args.Length; i++)
                {
                    if (i > 0) sb.Append(' ');
                    sb.Append(Quote(args[i]));
                }
                psi.Arguments = sb.ToString();
            }
            psi.UseShellExecute = false;
            Process.Start(psi);
            return 0;
        }
        catch
        {
            return 1;
        }
    }
}
