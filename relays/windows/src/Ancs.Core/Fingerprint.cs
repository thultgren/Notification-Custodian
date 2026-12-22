using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;

namespace Custodian.Ancs;

/// <summary>
/// Identifies an alert by its content, without revealing it. This is keyed: a plain
/// hash of a short text, such as a 6-digit code, could be reversed by trying every value.
/// </summary>
public static class Fingerprint
{
    public static string Compute(ReadOnlySpan<byte> key, params ReadOnlySpan<string?> fields)
    {
        using var hmac = IncrementalHash.CreateHMAC(HashAlgorithmName.SHA256, key);
        Span<byte> length = stackalloc byte[4];
        foreach (var field in fields)
        {
            // Length prefixes keep ("ab","c") and ("a","bc") different.
            var bytes = Encoding.UTF8.GetBytes(field ?? "");
            BinaryPrimitives.WriteInt32LittleEndian(length, bytes.Length);
            hmac.AppendData(length);
            hmac.AppendData(bytes);
        }
        return Convert.ToHexStringLower(hmac.GetHashAndReset().AsSpan(0, 8));
    }
}
