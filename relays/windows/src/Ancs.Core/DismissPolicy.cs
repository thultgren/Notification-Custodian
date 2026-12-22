namespace Custodian.Ancs;

public enum DismissDecision { Allowed, IncomingCall, NoNegativeAction, LabelNotAllowed }

/// <summary>
/// Decides whether the ANCS negative action is safe to use as "dismiss". The action
/// can mean something else, such as declining a call.
/// </summary>
public static class DismissPolicy
{
    public static readonly IReadOnlyList<string> DefaultLabels = ["Clear"];

    public static DismissDecision Evaluate(
        AncsCategory category, AncsEventFlags flags, string? negativeLabel, IEnumerable<string> allowedLabels)
    {
        // Not configurable: no label setting may ever allow acting on a call.
        if (category == AncsCategory.IncomingCall) return DismissDecision.IncomingCall;
        if (!flags.HasFlag(AncsEventFlags.NegativeAction)) return DismissDecision.NoNegativeAction;
        return negativeLabel is not null && allowedLabels.Contains(negativeLabel.Trim(), StringComparer.OrdinalIgnoreCase)
            ? DismissDecision.Allowed
            : DismissDecision.LabelNotAllowed;
    }
}
