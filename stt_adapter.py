import importlib.util
import os
import re
import shutil
import numpy as np

# imageio-ffmpeg ikilisini .venv/Scripts/ffmpeg.exe olarak kopyala ve PATH'e ekle
try:
    import imageio_ffmpeg
    src_ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    ffmpeg_dir = os.path.dirname(src_ffmpeg)
    os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

    venv_scripts = os.path.join(os.getcwd(), ".venv", "Scripts")
    target_ffmpeg = os.path.join(venv_scripts, "ffmpeg.exe")
    if os.path.isdir(venv_scripts) and not os.path.exists(target_ffmpeg):
        shutil.copy2(src_ffmpeg, target_ffmpeg)
    if os.path.isdir(venv_scripts):
        os.environ["PATH"] = venv_scripts + os.pathsep + os.environ.get("PATH", "")
except Exception as e:
    print(f"[STT Adaptörü Uyarı] ffmpeg ayarlanırken uyarı: {e}")

_whisper_model = None
LAST_RAW_TRANSCRIPT = ""   # son Whisper ham çıktısı (normalizasyondan önce); arayüz hata ayıklama için gösterir
# Başlangıç değeri gerçek kuruluma göre belirlenir (önceden koşulsuz True idi: Whisper kurulu olmasa bile
# arayüz "Aktif" gösteriyordu). Model ilk sesli komutta yüklenir; yükleme başarısız olursa False olur.
WHISPER_AVAILABLE = (
    importlib.util.find_spec("whisper") is not None and importlib.util.find_spec("imageio_ffmpeg") is not None
)

# Whisper'a sahnenin sözcük dağarcığını ve komut kalıplarını öğreten bağlam ipucu.
# Whisper bu metni "önceki konuşma" gibi kullanır: doğal cümleler, tek tek kelime listesinden daha iyi çalışır.
# Sınır: ~224 token; bu metin bunun rahatça altındadır.
DOMAIN_INITIAL_PROMPT = (
    "Kırmızı küpü beyaz masanın üstüne koy. Mavi küpü yuvarlak masaya yerleştir. "
    "Yeşil küreyi 3 birim ileri al. Sarı silindiri 2 birim yukarı kaldır. "
    "Aracı kahverengi kapıya kadar ilerlet. Kamyoneti sarı kapıya sür. "
    "Sandalyeyi masanın yanına çek. Küpü kürenin sağına koy. Elektrikli kamyoneti kapının önüne götür. "
    "Kırmızı küp ile mavi küpün yerini değiştir. Küreyi küpün altına yerleştir. "
    "Küpü 1 birim sola, 4 birim sağa, 5 birim geri kaydır, aşağı indir. "
    "Önceki konumuna geri al. Başlangıç konumuna döndür."
)


# --- Sessizlik / düşük güven koruması --------------------------------------------------------
# Canlı testte (L9) tamamen sessiz kayıt, domain ipucu cümlelerine benzeyen bir komut olarak
# yazıya döküldü. Whisper sessizlikte ipucu metnini 'hayal edebilir'; bu yüzden ses enerjisi ve
# segment güveni kontrol edilir. Eşikler muhafazakârdır: düşük sesli ama gerçek konuşma geçer.
SILENCE_RMS_THRESHOLD = 0.004      # 16 kHz float32 [-1, 1] ölçeğinde; ortam gürültüsü genelde <0.003
NO_SPEECH_PROB_LIMIT = 0.6
AVG_LOGPROB_LIMIT = -1.0


def audio_is_silent(audio: np.ndarray) -> bool:
    """Kayıt (neredeyse) tamamen sessizse True. Boş dizi de sessiz sayılır."""
    if audio is None or len(audio) == 0:
        return True
    return float(np.sqrt(np.mean(np.square(audio.astype(np.float32))))) < SILENCE_RMS_THRESHOLD


def segments_unreliable(result: dict) -> bool:
    """Whisper segmentlerinin tümü 'konuşma yok' ve düşük güven işaretliyorsa True (hayal ürünü metin)."""
    segs = result.get("segments") or []
    if not segs:
        return False  # segment bilgisi yoksa karar vermeyiz; metin boşsa zaten reddedilir
    return all(
        float(sg.get("no_speech_prob", 0.0)) > NO_SPEECH_PROB_LIMIT and float(sg.get("avg_logprob", 0.0)) < AVG_LOGPROB_LIMIT
        for sg in segs
    )


def _load_audio_without_external_ffmpeg(file: str, sr: int = 16000) -> np.ndarray:
    """Ses dosyasını doğrudan 16 kHz mono float32 numpy dizisine çevirir."""
    import subprocess
    import imageio_ffmpeg

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_exe,
        "-nostdin",
        "-threads", "0",
        "-i", file,
        "-f", "s16le",
        "-ac", "1",
        "-acodec", "pcm_s16le",
        "-ar", str(sr),
        "-"
    ]
    out = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(out, np.int16).flatten().astype(np.float32) / 32768.0


def get_whisper_model():
    """Türkçe başarımı yüksek olan OpenAI Whisper ('small') modelini yükler."""
    global _whisper_model, WHISPER_AVAILABLE
    if _whisper_model is not None:
        return _whisper_model

    try:
        import whisper
        import whisper.audio

        whisper.audio.load_audio = _load_audio_without_external_ffmpeg

        print("[STT Adaptörü] OpenAI Whisper ('small') modeli yükleniyor...")
        _whisper_model = whisper.load_model("small", device="cpu")
        WHISPER_AVAILABLE = True
        print("[STT Adaptörü] OpenAI Whisper ('small') modeli başarıyla hazırlandı.")
        return _whisper_model
    except Exception as e:
        WHISPER_AVAILABLE = False
        print(f"[STT Adaptörü Uyarı] Whisper başlatılamadı (Yazılı mod aktif): {e}")
        return None


def turkish_lower(text: str) -> str:
    """Türkçe karakter duyarlı küçük harf dönüşümü (İ -> i, I -> ı)."""
    text = text.replace("İ", "i").replace("I", "ı")
    return text.lower()


def normalize_turkish_text(raw_text: str) -> str:
    """
    Türkçe metin normalizasyonu:
    - Türkçe karakter uyumlu küçük harf dönüşümü
    - Dolgu kelimeleri temizleme
    - Yazıyla yazılan sayıları rakama çevirme
    - "birim" -> "1" karışıklığını ve nesne/fiil fonetik kaymalarını düzeltme
    """
    if not raw_text or not isinstance(raw_text, str):
        return ""

    cleaned = turkish_lower(raw_text.strip())
    # Kesme işareti korunur: "chair_1'i", "Y'nin" gibi ekler komutun anlamını taşır.
    cleaned = cleaned.replace("’", "'")
    cleaned = re.sub(r"[^\w\s.,'-]", " ", cleaned)

    # 1. Konuşma dolgu kelimelerini temizle
    filler_words = [
        # tek harfli dolgular yalnızca bağımsız sözcükse silinir ("küp'e" içindeki ek korunur)
        r"(?<![\w'])ı+\b", r"(?<![\w'])e+\b", r"(?<![\w'])a+\b",
        r"\bşey\b", r"\byani\b", r"\bişte\b",
        r"\bhani\b", r"\bfalan\b", r"\bfilan\b",
        r"\bmesela\b", r"\blütfen\b"
    ]
    for pattern in filler_words:
        cleaned = re.sub(pattern, " ", cleaned)

    # 2. Yazıyla algılanan sayıları rakama dönüştür
    #    "bir önceki konumuna" gibi deyimlerde "bir" sayı değildir; dönüştürülmez.
    # Bileşik sayılar: "yirmi bir" -> 21, "on iki" -> 12, "otuz" -> 30 (tek tek çevrilirse "20 1" gibi bozulurdu)
    units = {"bir": 1, "iki": 2, "üç": 3, "dört": 4, "beş": 5, "altı": 6, "yedi": 7, "sekiz": 8, "dokuz": 9}
    tens = {"on": 10, "yirmi": 20, "otuz": 30, "kırk": 40, "elli": 50}
    cleaned = re.sub(
        r"\b(on|yirmi|otuz|kırk|elli)\b(?:\s+(bir|iki|üç|dört|beş|altı|yedi|sekiz|dokuz)\b)?",
        lambda m: str(tens[m.group(1)] + (units[m.group(2)] if m.group(2) else 0)),
        cleaned,
    )
    number_map = {
        r"\bbir\b(?!\s+(?:önceki|daha|kez|kere|tane))": "1",
        r"\biki\b": "2",
        r"\büç\b": "3",
        r"\bdört\b": "4",
        r"\bbeş\b": "5",
        r"\baltı\b": "6",
        r"\byedi\b": "7",
        r"\bsekiz\b": "8",
        r"\bdokuz\b": "9",
        r"\bon\b": "10",
    }
    for word_pattern, digit in number_map.items():
        cleaned = re.sub(word_pattern, digit, cleaned)

    # "bir buçuk" -> 1.5, "iki buçuk" -> 2.5, "yarım birim" -> 0.5 birim
    cleaned = re.sub(r"\b(\d+)\s+buçuk\b", r"\1.5", cleaned)
    cleaned = re.sub(r"\byarım\b", "0.5", cleaned)

    # 3. "birim" kelimesinin "1" veya birleşik yazılma hatalarını düzelt
    cleaned = re.sub(r"\bkibirim\b", "2 birim", cleaned)
    cleaned = re.sub(r"\b1im\b", "birim", cleaned)
    cleaned = re.sub(r"\b1\s*im\b", "birim", cleaned)
    cleaned = re.sub(r"\b(\d+)\s+1\b", r"\1 birim", cleaned)
    cleaned = re.sub(r"\b(\d+)\s+1\s+(sağa|sola|yukarı|aşağı|ileri|geri)\b", r"\1 birim \2", cleaned)
    # "21'in sağa", "5 'e ileri": 'birim' sözcüğü ek gibi duyulmuş (STT)
    cleaned = re.sub(r"\b(\d+)(?:\s*'\s*(?:in|ın|un|ün|i|ı|u|ü)|\s+(?:in|ın|un|ün))\s+(sağa|sola|yukarı|aşağı|ileri|geri)\b", r"\1 birim \2", cleaned)

    # 4. Sık görülen Türkçe STT nesne/fiil fonetik hatalarını düzelt
    phonetic_fixes = {
        r"\bselindere\b": "silindiri",
        r"\bselindir\b": "silindir",
        r"\bsilindere\b": "silindiri",
        r"\bsilindir\s+in\b": "silindiri",
        r"\bsilindir\s+i\b": "silindiri",
        r"\bkupü\b": "küpü",
        r"\bkupu\b": "küpü",
        r"\bkup\b": "küp",
        r"\bküp\s+ü\b": "küpü",
        r"\bkureyi\b": "küreyi",
        r"\bkure\b": "küre",
        r"\bküre\s+yi\b": "küreyi",
        r"\bkalır\b": "kaldır",
    }
    for wrong_pattern, correct_word in phonetic_fixes.items():
        cleaned = re.sub(wrong_pattern, correct_word, cleaned)

    return re.sub(r"\s+", " ", cleaned).strip(" .,")


def transcribe_audio(audio_filepath: str) -> tuple[bool, str]:
    """
    Resmi OpenAI Whisper ('small' + domain prompt) ile sesi Türkçe metne çevirir.
    """
    if not audio_filepath or not os.path.exists(audio_filepath):
        return False, "Ses kaydı bulunamadı. Kaydı durdurup 1 saniye bekledikten sonra gönderin."

    model = get_whisper_model()
    if model is None:
        return False, "Ses modülü şu an devre dışı (Bağlantı korundu). Yazılı olarak devam edebilirsiniz."

    try:
        audio_array = _load_audio_without_external_ffmpeg(audio_filepath)
        if audio_is_silent(audio_array):
            print("[STT] Kayıt sessiz; Whisper çalıştırılmadı.")
            return False, "Seste anlaşılır bir konuşma tespit edilemedi."
        result = model.transcribe(
            audio_array,
            language="tr",
            initial_prompt=DOMAIN_INITIAL_PROMPT,
            temperature=0.0,
            beam_size=5,                       # kısa komutlarda açgözlü çözümden belirgin şekilde daha isabetli
            condition_on_previous_text=False,  # bir pencerenin hatası sonrakine taşınmasın
            fp16=False
        )
        global LAST_RAW_TRANSCRIPT
        raw_transcript = result.get("text", "").strip()
        LAST_RAW_TRANSCRIPT = raw_transcript
        print(f"[STT Ham Çıktı] '{raw_transcript}'")

        if not raw_transcript or segments_unreliable(result):
            if raw_transcript:
                print(f"[STT] Düşük güvenli segmentler (konuşma yok olasılığı yüksek) reddedildi: '{raw_transcript}'")
            return False, "Seste anlaşılır bir konuşma tespit edilemedi."

        normalized = normalize_turkish_text(raw_transcript)
        print(f"[STT Normalize] '{normalized}'")

        if not normalized:
            return False, "Sadece dolgu kelimeler algılandı, geçerli bir komut bulunamadı."

        return True, normalized

    except Exception as e:
        print(f"[STT Adaptörü Hata] {e}")
        return False, "Ses işlenirken geçici bir hata oluştu (Bağlantı korundu). Yazılı olarak devam edebilirsiniz."