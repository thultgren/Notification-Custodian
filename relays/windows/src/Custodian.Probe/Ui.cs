namespace Custodian.Probe;

internal static class Ui
{
    private static readonly Lock Gate = new();

    public static void Info(string text) => Write(text, null);
    public static void Good(string text) => Write(text, ConsoleColor.Green);
    public static void Problem(string text) => Write(text, ConsoleColor.Yellow);
    public static void Heading(string text) => Write($"\n{text}", ConsoleColor.Cyan);

    private static void Write(string text, ConsoleColor? color)
    {
        lock (Gate)
        {
            if (color is { } c) Console.ForegroundColor = c;
            // Alert text is untrusted: control characters could rewrite the terminal.
            Console.WriteLine(string.Concat(text.Where(ch => ch == '\n' || !char.IsControl(ch))));
            Console.ResetColor();
        }
    }

    public static string Ask(string question)
    {
        lock (Gate) Console.Write($"{question} ");
        return Console.ReadLine()?.Trim() ?? "q"; // Closed input means quit.
    }

    public static bool Confirm(string question) =>
        Ask($"{question} (y/n)").StartsWith("y", StringComparison.OrdinalIgnoreCase);
}
