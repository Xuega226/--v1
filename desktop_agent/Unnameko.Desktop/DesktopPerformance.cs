using System.IO;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Brush = System.Windows.Media.Brush;

namespace Unnameko.Desktop;

internal readonly record struct DesktopRenderPolicy(bool Animate, bool Waveform, bool Progress)
{
    public static DesktopRenderPolicy For(bool visible, bool minimized, bool playing, bool waveformVisible)
    {
        var active = visible && !minimized;
        return new(active, active && playing && waveformVisible, active && playing && waveformVisible);
    }
}

internal static class DesktopImageLoader
{
    // Leave room for hover/reaction scaling; bucket DPI sizes to avoid tiny resize reloads.
    public static int AvatarPixels(double dpi) => Math.Clamp(
        (int)Math.Ceiling(224 * Math.Max(1, dpi) * 1.15 / 64) * 64, 256, 1254);

    public static BitmapImage Load(Uri uri, int pixels, bool constrainHeight = false)
    {
        var image = new BitmapImage();
        image.BeginInit();
        image.CacheOption = BitmapCacheOption.OnLoad;
        // WPF's URI cache can otherwise retain the original decode when DPI changes.
        image.CreateOptions = BitmapCreateOptions.IgnoreImageCache;
        if (constrainHeight) image.DecodePixelHeight = Math.Max(1, pixels);
        else image.DecodePixelWidth = Math.Max(1, pixels);
        image.UriSource = uri;
        image.EndInit();
        image.Freeze();
        return image;
    }

    public static BitmapImage Preview(string path, int widthPixels, int heightPixels)
    {
        // Header metadata selects the limiting axis; no full-sized pixel decode is needed.
        using var stream = File.OpenRead(path);
        var decoder = BitmapDecoder.Create(stream, BitmapCreateOptions.DelayCreation, BitmapCacheOption.None);
        var frame = decoder.Frames[0];
        var heightLimited = (double)frame.PixelWidth / frame.PixelHeight < (double)widthPixels / heightPixels;
        return Load(new Uri(Path.GetFullPath(path)), heightLimited ? Math.Min(heightPixels, frame.PixelHeight)
                    : Math.Min(widthPixels, frame.PixelWidth), heightLimited);
    }
}

internal sealed class ChatTranscriptBuffer
{
    private readonly TextBlock _view;
    private readonly Brush _headingBrush;
    private readonly Brush _bodyBrush;
    private readonly int _maxEntries;
    private readonly int _maxCharacters;
    private readonly Queue<Run> _entries = new();
    private readonly StringBuilder _pending = new();
    private Run? _streamRun;
    private int _characters;
    public int EntryCount => _entries.Count;
    public int CharacterCount => _characters;
    public bool HasPending => _pending.Length > 0;

    public ChatTranscriptBuffer(TextBlock view, Brush headingBrush, Brush bodyBrush,
                                int maxEntries = 200, int maxCharacters = 64000)
    {
        _view = view;
        _headingBrush = headingBrush;
        _bodyBrush = bodyBrush;
        _maxEntries = Math.Max(2, maxEntries);
        _maxCharacters = Math.Max(256, maxCharacters);
        // Preserve the initial welcome as part of the same bounded transcript.
        var welcome = new TextRange(view.ContentStart, view.ContentEnd).Text;
        view.Inlines.Clear();
        if (!string.IsNullOrEmpty(welcome)) Append(welcome, false);
    }

    public void BeginReply() { Flush(); _streamRun = null; }

    public void QueueToken(string text)
    {
        _pending.Append(text);
        // Even an unusually large single chunk is bounded before the dispatcher tick.
        if (_pending.Length > _maxCharacters)
        {
            var bounded = TrimText(_pending.ToString());
            _pending.Clear();
            _pending.Append(bounded);
        }
    }

    public void Append(string text, bool heading)
    {
        Flush();
        _streamRun = null;
        AddRun(TrimText(text), heading);
        Trim();
    }

    public bool Flush()
    {
        if (_pending.Length == 0) return false;
        _streamRun ??= AddRun(string.Empty, false);
        _characters -= _streamRun.Text.Length;
        _streamRun.Text = TrimText(_streamRun.Text + _pending);
        _characters += _streamRun.Text.Length;
        _pending.Clear();
        Trim();
        return true;
    }

    private Run AddRun(string text, bool heading)
    {
        var run = new Run(text) { FontWeight = heading ? FontWeights.SemiBold : FontWeights.Normal,
                                Foreground = heading ? _headingBrush : _bodyBrush };
        _view.Inlines.Add(run);
        _entries.Enqueue(run);
        _characters += text.Length;
        return run;
    }

    private string TrimText(string text)
    {
        if (text.Length <= _maxCharacters) return text;
        const string marker = "[较早的显示内容已省略]\n";
        var start = text.Length - (_maxCharacters - marker.Length);
        // Keep emoji/supplementary characters intact at the retained tail boundary.
        if (char.IsLowSurrogate(text[start]) && char.IsHighSurrogate(text[start - 1])) start++;
        return marker + text[start..];
    }

    private void Trim()
    {
        while (_entries.Count > 1 && (_entries.Count > _maxEntries || _characters > _maxCharacters))
        {
            var first = _entries.Dequeue();
            _characters -= first.Text.Length;
            _view.Inlines.Remove(first);
        }
    }
}
