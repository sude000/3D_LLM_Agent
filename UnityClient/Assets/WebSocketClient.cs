using System;
using System.Collections;
using System.Collections.Generic;
using System.Text;
using System.Threading.Tasks;
using UnityEngine;
using NativeWebSocket;

// ------------------------------------------------------------------
// JSON veri sýnýflarý (Unity JsonUtility ile uyumlu)
// ------------------------------------------------------------------
[Serializable]
public class SingleCommand
{
    public string action;
    public string target;
    public float[] pos;
    public int group;   // 0: tek baþýna; ayný (sýfýrdan farklý) deðerli ardýþýk adýmlar EÞZAMANLI oynatýlýr
}

[Serializable]
public class MultiCommandData
{
    public string type;
    public List<SingleCommand> actions = new List<SingleCommand>();
}

[Serializable]
public class ObjectState
{
    public string name;
    public string color;
    public string kind;
    public bool movable;
    public float[] position;
    public float[] bounds_center;
    public float[] size;
}

[Serializable]
public class SceneStateData
{
    public string type = "scene_state";
    public List<ObjectState> objects = new List<ObjectState>();
}

/// <summary>Python'a gönderilen eylem sonucu geri bildirimi.</summary>
[Serializable]
public class ActionResultData
{
    public string type = "action_result";
    public bool ok = true;
    public int executed;
    public int total;
    public string message = "";
}

/// <summary>Python'a "komutu aldým, tahmini süre X sn" bildirimi (Python bekleme süresini buna göre ayarlar).</summary>
[Serializable]
public class ActionAckData
{
    public string type = "action_ack";
    public int total;
    public float estimated_seconds;
}

/// <summary>Otomatik renk tespitini nesne bazýnda ezmek için (ör. dokulu prefab'lar).</summary>
[Serializable]
public class ColorOverride
{
    public string objectName;   // örn. round_table
    public string color;        // örn. kahverengi
}

/// <summary>
/// Python ajaný ile WebSocket üzerinden haberleþir:
///   - Baðlanýnca ve her eylem paketinden sonra sahne durumunu (scene_state) gönderir.
///   - Gelen eylem paketlerini (move) sýrayla, yumuþak hareketle uygular.
///   - Her paketten sonra eylem sonucunu (action_result) bildirir.
/// </summary>
public class WebSocketClient : MonoBehaviour
{
    [Header("Baðlantý")]
    public string serverUrl = "ws://localhost:8080";
    [Min(0.5f)] public float reconnectDelaySeconds = 3f;

    [Header("Etkileþimli Nesneler Listesi")]
    public List<GameObject> interactiveObjects = new List<GameObject>();

    [Header("Hareket Animasyonu")]
    [Tooltip("Kapalýysa nesneler anýnda ýþýnlanýr.")]
    public bool smoothMovement = true;
    [Min(0.1f)] public float moveSpeed = 8f;            // birim / saniye
    [Min(0.05f)] public float minStepDuration = 0.15f;  // sn
    [Min(0.1f)] public float maxStepDuration = 1.2f;    // sn
    [Tooltip("Bir paketin toplam animasyon süresi bu deðeri aþarsa adýmlar orantýlý hýzlandýrýlýr.")]
    [Min(1f)] public float maxTotalDuration = 8f;       // sn
    [Min(0f)] public float pauseBetweenSteps = 0.05f;   // sn

    [Header("Otomatik Senkron")]
    [Tooltip("Sahnede (ör. editörde elle) bir þey deðiþirse yeni durumu Python'a kendiliðinden gönderir. 0 = kapalý.")]
    [Min(0f)] public float autoSyncSeconds = 1f;

    [Header("Renk Tespiti")]
    [Tooltip("Otomatik tespit yanlýþsa nesne adýna göre rengi elle belirleyin (ör. round_table -> kahverengi).")]
    public List<ColorOverride> colorOverrides = new List<ColorOverride>();

    private WebSocket websocket;
    private bool isQuitting;
    private bool sendStateRequested;
    private bool isExecuting;
    private float nextAutoSync;
    private string lastStateJson;

    private readonly Queue<string> incoming = new Queue<string>();
    private readonly object queueLock = new object();
    private readonly Dictionary<string, GameObject> lookup = new Dictionary<string, GameObject>();

    private bool IsOpen => websocket != null && websocket.State == WebSocketState.Open;

    // ------------------------------------------------------------------
    // YAÞAM DÖNGÜSÜ
    // ------------------------------------------------------------------
    private void Awake()
    {
        // Editör/uygulama odak dýþýndayken (tarayýcýdaki Gradio panelini kullanýrken) Unity durmasýn
        Application.runInBackground = true;
    }

    private void Start()
    {
        BuildLookup();
        _ = ConnectLoop();
    }

    private void Update()
    {
#if !UNITY_WEBGL || UNITY_EDITOR
        websocket?.DispatchMessageQueue();
#endif
        // Að thread'inden gelen istekler Unity API'sine yalnýzca ana thread'de dokunur
        if (sendStateRequested && IsOpen)
        {
            sendStateRequested = false;
            _ = SendSceneStateAsync();
        }

        if (!isExecuting)
        {
            string next = null;
            lock (queueLock)
            {
                if (incoming.Count > 0) next = incoming.Dequeue();
            }
            if (next != null) StartCoroutine(ExecuteMessage(next));
        }

        // Elle yapýlan deðiþiklikleri (editörde sürükleme vb.) fark et ve Python'a bildir.
        // Paket kuyruktan alýndýktan SONRA kontrol edilir: eylem paketiyle ayný karede eski durum göndermez.
        // Hareket sürerken ve deðiþiklik yoksa göndermez (Python'un eylem sonrasý bekleme mantýðýný bozmaz).
        if (autoSyncSeconds > 0f && IsOpen && !isExecuting && Time.unscaledTime >= nextAutoSync)
        {
            nextAutoSync = Time.unscaledTime + autoSyncSeconds;
            string json = GetSceneStateJson();
            if (json != lastStateJson)
            {
                lastStateJson = json;
                _ = SendTextSafe(json);
            }
        }
    }

    private void OnDestroy() => Shutdown();
    private void OnApplicationQuit() => Shutdown();

    private void Shutdown()
    {
        isQuitting = true;
        if (websocket != null && websocket.State == WebSocketState.Open)
        {
            _ = websocket.Close();
        }
    }

    private void BuildLookup()
    {
        lookup.Clear();
        foreach (GameObject go in interactiveObjects)
        {
            if (go == null) continue;
            string key = go.name.ToLowerInvariant();
            if (lookup.ContainsKey(key))
            {
                Debug.LogWarning($"[Unity] Ayný isimde birden fazla nesne var: '{go.name}'. Nesne adlarý benzersiz olmalý.");
                continue;
            }
            lookup[key] = go;
        }
    }

    // ------------------------------------------------------------------
    // BAÐLANTI (tek döngü: kopunca bekle, yeniden baðlan)
    // ------------------------------------------------------------------
    private async Task ConnectLoop()
    {
        while (!isQuitting)
        {
            websocket = new WebSocket(serverUrl);

            websocket.OnOpen += () =>
            {
                Debug.Log("[Unity] WebSocket baðlantýsý baþarýlý.");
                sendStateRequested = true;
            };
            websocket.OnError += (e) => Debug.LogWarning("[Unity] WebSocket hatasý: " + e);
            websocket.OnClose += (code) => Debug.LogWarning("[Unity] WebSocket kapandý: " + code);
            websocket.OnMessage += (bytes) =>
            {
                string message = Encoding.UTF8.GetString(bytes);
                Debug.Log("[Unity] Gelen mesaj: " + message);
                lock (queueLock) { incoming.Enqueue(message); }
            };

            try
            {
                // NativeWebSocket: baðlantý kapanana kadar bu çaðrý geri dönmez
                await websocket.Connect();
            }
            catch (Exception ex)
            {
                Debug.LogWarning("[Unity] Baðlanýlamadý: " + ex.Message);
            }

            if (isQuitting) break;
            Debug.Log($"[Unity] {reconnectDelaySeconds:0.#} sn sonra yeniden baðlanýlacak...");
            await Task.Delay(TimeSpan.FromSeconds(reconnectDelaySeconds));
        }
    }

    private async Task SendTextSafe(string message)
    {
        try
        {
            if (IsOpen) await websocket.SendText(message);
        }
        catch (Exception ex)
        {
            Debug.LogWarning("[Unity] Mesaj gönderilemedi: " + ex.Message);
        }
    }

    private async Task SendSceneStateAsync()
    {
        string json = GetSceneStateJson();   // Unity API: ana thread'de üretilir
        lastStateJson = json;
        await SendTextSafe(json);
        Debug.Log("[Unity] Sahne durumu Python'a gönderildi: " + json);
    }

    [ContextMenu("Sahne durumunu þimdi gönder")]
    public void SendSceneStateToPython() => _ = SendSceneStateAsync();

    // ------------------------------------------------------------------
    // EYLEM ÝÞLEME (sýralý, tek seferde bir paket)
    // ------------------------------------------------------------------
    private IEnumerator ExecuteMessage(string json)
    {
        isExecuting = true;

        MultiCommandData data = null;
        var result = new ActionResultData();
        try
        {
            data = JsonUtility.FromJson<MultiCommandData>(json);
        }
        catch (Exception ex)
        {
            result.ok = false;
            result.message = "JSON ayrýþtýrýlamadý: " + ex.Message;
        }

        // Python komuttan önce güncel sahneyi ister
        if (data != null && data.type == "request_scene_state")
        {
            sendStateRequested = true;
            isExecuting = false;
            yield break;
        }

        if (data != null && data.actions != null && data.actions.Count > 0)
        {
            result.total = data.actions.Count;
            var errors = new List<string>();

            // Toplam süreyi tahmin et, gerekirse hýzlandýr ve Python'a bildir
            float durationScale = 1f;
            float estimated = EstimateTotalDuration(data.actions);
            if (estimated > maxTotalDuration)
            {
                durationScale = maxTotalDuration / estimated;
                estimated = maxTotalDuration;
            }
            _ = SendTextSafe(JsonUtility.ToJson(new ActionAckData { total = data.actions.Count, estimated_seconds = estimated }));

            int i = 0;
            while (i < data.actions.Count)
            {
                // Ayný (sýfýrdan farklý) gruptaki ardýþýk adýmlarý topla: taþýyýcý + üstündeki nesneler tek parça gider
                int g = data.actions[i] != null ? data.actions[i].group : 0;
                int end = i + 1;
                if (g != 0)
                    while (end < data.actions.Count && data.actions[end] != null && data.actions[end].group == g) end++;

                var batch = new List<KeyValuePair<GameObject, Vector3>>();
                for (int k = i; k < end; k++)
                    if (TryResolveStep(data.actions[k], k, errors, out GameObject obj, out Vector3 offset))
                        batch.Add(new KeyValuePair<GameObject, Vector3>(obj, offset));

                if (batch.Count == 1)
                {
                    yield return MoveRoutine(batch[0].Key, batch[0].Value, durationScale);
                }
                else if (batch.Count > 1)
                {
                    int running = batch.Count;
                    foreach (var kv in batch)
                        StartCoroutine(RunAndSignal(MoveRoutine(kv.Key, kv.Value, durationScale), () => running--));
                    yield return new WaitUntil(() => running <= 0);
                }

                foreach (var kv in batch)
                    Debug.Log($"[Unity] Adým {i + 1}/{data.actions.Count}: {kv.Key.name} {kv.Value} kaydýrýldý. Yeni konum: {kv.Key.transform.position}");
                result.executed += batch.Count;
                i = end;

                if (i < data.actions.Count && pauseBetweenSteps > 0f)
                    yield return new WaitForSeconds(pauseBetweenSteps);
            }

            result.ok = errors.Count == 0;
            if (!result.ok) result.message = string.Join("; ", errors);
        }
        else if (result.ok)
        {
            // Eylem içermeyen mesaj (ör. baþka tür paket): yok say
            isExecuting = false;
            yield break;
        }

        // Dönüþümlerin/Bounds'un güncellenmesi için bir kare bekle, sonra sonucu ve güncel sahneyi bildir
        yield return null;
        _ = SendTextSafe(JsonUtility.ToJson(result));
        _ = SendSceneStateAsync();

        isExecuting = false;
    }

    private bool TryResolveStep(SingleCommand cmd, int index, List<string> errors, out GameObject obj, out Vector3 offset)
    {
        obj = null;
        offset = Vector3.zero;
        if (cmd == null || cmd.action != "move")
        {
            errors.Add($"adým {index + 1}: desteklenmeyen eylem");
            return false;
        }
        if (string.IsNullOrEmpty(cmd.target) ||
            !lookup.TryGetValue(cmd.target.ToLowerInvariant(), out obj) || obj == null)
        {
            errors.Add($"adým {index + 1}: '{cmd.target}' nesnesi bulunamadý");
            return false;
        }
        if (cmd.pos == null || cmd.pos.Length != 3 ||
            float.IsNaN(cmd.pos[0]) || float.IsNaN(cmd.pos[1]) || float.IsNaN(cmd.pos[2]) ||
            float.IsInfinity(cmd.pos[0]) || float.IsInfinity(cmd.pos[1]) || float.IsInfinity(cmd.pos[2]))
        {
            errors.Add($"adým {index + 1}: pos geçersiz");
            return false;
        }
        offset = new Vector3(cmd.pos[0], cmd.pos[1], cmd.pos[2]);
        return true;
    }

    private IEnumerator RunAndSignal(IEnumerator routine, Action done)
    {
        yield return StartCoroutine(routine);
        done();
    }

    private float StepDuration(float distance) =>
        Mathf.Clamp(distance / moveSpeed, minStepDuration, maxStepDuration);

    private float EstimateTotalDuration(List<SingleCommand> actions)
    {
        float total = 0f;
        int prevGroup = 0;
        foreach (SingleCommand c in actions)
        {
            if (c == null || c.pos == null || c.pos.Length != 3) continue;
            // Eþzamanlý grubun yalnýzca ilk adýmý süreye eklenir (grup üyeleri ayný ötelemeyi birlikte yapar)
            if (c.group != 0 && c.group == prevGroup) continue;
            prevGroup = c.group;
            total += StepDuration(new Vector3(c.pos[0], c.pos[1], c.pos[2]).magnitude) + pauseBetweenSteps;
        }
        return total;
    }

    private IEnumerator MoveRoutine(GameObject obj, Vector3 offset, float durationScale = 1f)
    {
        // Fizik motoru animasyonla çakýþmasýn: hareket süresince kinematik yap
        Rigidbody rb = obj.GetComponent<Rigidbody>();
        bool wasKinematic = false;
        if (rb != null)
        {
            wasKinematic = rb.isKinematic;
            rb.isKinematic = true;
        }

        Vector3 start = obj.transform.position;
        Vector3 end = start + offset;

        if (!smoothMovement || offset.magnitude < 1e-4f)
        {
            obj.transform.position = end;
        }
        else
        {
            float duration = Mathf.Max(StepDuration(offset.magnitude) * durationScale, 0.03f);
            float t = 0f;
            while (t < 1f)
            {
                if (obj == null) yield break;
                t += Time.deltaTime / duration;
                obj.transform.position = Vector3.Lerp(start, end, Mathf.SmoothStep(0f, 1f, Mathf.Clamp01(t)));
                yield return null;
            }
            if (obj != null) obj.transform.position = end;
        }

        if (obj != null && rb != null) rb.isKinematic = wasKinematic;
    }

    // ------------------------------------------------------------------
    // SAHNE DURUMU
    // ------------------------------------------------------------------
    public string GetSceneStateJson()
    {
        var stateData = new SceneStateData();

        foreach (GameObject obj in interactiveObjects)
        {
            if (obj == null) continue;

            string lowerName = obj.name.ToLowerInvariant();
            var state = new ObjectState
            {
                name = lowerName,
                color = DetectObjectColor(obj),
                kind = InferObjectKind(lowerName),
            };
            state.movable = InferMovable(state.kind);

            Vector3 pos = obj.transform.position;
            state.position = new[] { R(pos.x), R(pos.y), R(pos.z) };

            Bounds b = GetCombinedBounds(obj);
            state.bounds_center = new[] { R(b.center.x), R(b.center.y), R(b.center.z) };
            state.size = new[]
            {
                R(Mathf.Max(b.size.x, 0.05f)),
                R(Mathf.Max(b.size.y, 0.05f)),
                R(Mathf.Max(b.size.z, 0.05f))
            };

            stateData.objects.Add(state);
        }

        return JsonUtility.ToJson(stateData);
    }

    private static float R(float v) => (float)Math.Round(v, 3);

    /// <summary>Tek veya çok parçalý (prefab) nesnenin dünya koordinatýndaki birleþik sýnýrlarý.</summary>
    private Bounds GetCombinedBounds(GameObject obj)
    {
        Renderer[] renderers = obj.GetComponentsInChildren<Renderer>();
        if (renderers.Length > 0)
        {
            Bounds combined = renderers[0].bounds;
            for (int i = 1; i < renderers.Length; i++) combined.Encapsulate(renderers[i].bounds);
            return combined;
        }

        Collider[] colliders = obj.GetComponentsInChildren<Collider>();
        if (colliders.Length > 0)
        {
            Bounds combined = colliders[0].bounds;
            for (int i = 1; i < colliders.Length; i++) combined.Encapsulate(colliders[i].bounds);
            return combined;
        }

        return new Bounds(obj.transform.position, Vector3.one);
    }

    private string InferObjectKind(string n)
    {
        if (n.Contains("truck") || n.Contains("car") || n.Contains("vehicle") || n.Contains("araba") || n.Contains("kamyon")) return "vehicle";
        if (n.Contains("table") || n.Contains("masa")) return "table";
        if (n.Contains("door") || n.Contains("kapý") || n.Contains("kapi")) return "door";
        if (n.Contains("chair") || n.Contains("sandalye")) return "chair";
        return "object";
    }

    // Sabit mobilya ve yapý elemanlarý (masa, kapý) hareket ettirilemez
    private bool InferMovable(string kind) => !(kind == "table" || kind == "door");

    // ------------------------------------------------------------------
    // RENK TESPÝTÝ
    // Öncelik: nesne adýndaki renk kelimesi -> malzeme rengi (HSV) -> malzeme adýndaki renk kelimesi
    // (Alt dize yerine kelime eþleþmesi: "colored" içindeki "red" yanlýþ eþleþmesi önlenir.)
    // ------------------------------------------------------------------
    private static readonly string[][] ColorWords =
    {
        new[] { "yellow", "sarý" }, new[] { "sari", "sarý" }, new[] { "brown", "kahverengi" }, new[] { "kahverengi", "kahverengi" },
        new[] { "white", "beyaz" }, new[] { "beyaz", "beyaz" }, new[] { "red", "kýrmýzý" }, new[] { "kirmizi", "kýrmýzý" },
        new[] { "blue", "mavi" }, new[] { "mavi", "mavi" }, new[] { "green", "yeþil" }, new[] { "yesil", "yeþil" },
        new[] { "black", "siyah" }, new[] { "siyah", "siyah" }, new[] { "gray", "gri" }, new[] { "grey", "gri" }, new[] { "gri", "gri" },
        new[] { "orange", "turuncu" }, new[] { "turuncu", "turuncu" }, new[] { "purple", "mor" }, new[] { "mor", "mor" },
    };
    private static readonly char[] Separators = { '_', ' ', '-', '.', '(', ')', '/' };

    private static string ColorFromWords(string text)
    {
        foreach (string token in text.ToLowerInvariant().Split(Separators, StringSplitOptions.RemoveEmptyEntries))
            foreach (string[] pair in ColorWords)
                if (token == pair[0]) return pair[1];
        return null;
    }

    private readonly Dictionary<Material, Color?> textureColorCache = new Dictionary<Material, Color?>();

    /// <summary>Malzemenin ana dokusunun ortalama rengi (okunabilir olmasý gerekmez; RenderTexture ile örneklenir).</summary>
    private Color? AverageTextureColor(Material mat)
    {
        if (textureColorCache.TryGetValue(mat, out Color? cached)) return cached;

        Texture tex = null;
        if (mat.HasProperty("_BaseMap")) tex = mat.GetTexture("_BaseMap");
        if (tex == null && mat.HasProperty("_MainTex")) tex = mat.GetTexture("_MainTex");
        if (tex == null) { textureColorCache[mat] = null; return null; }

        const int N = 16;
        RenderTexture rt = RenderTexture.GetTemporary(N, N, 0, RenderTextureFormat.ARGB32);
        Color? result = null;
        RenderTexture prev = RenderTexture.active;
        try
        {
            Graphics.Blit(tex, rt);
            RenderTexture.active = rt;
            var tmp = new Texture2D(N, N, TextureFormat.RGBA32, false);
            tmp.ReadPixels(new Rect(0, 0, N, N), 0, 0);
            Color[] px = tmp.GetPixels();
            Destroy(tmp);

            Color sum = Color.black; int count = 0;
            foreach (Color c in px)
            {
                if (c.a < 0.5f) continue;
                sum += c; count++;
            }
            if (count > 0) result = sum / count;
        }
        catch (Exception ex)
        {
            Debug.LogWarning("[Unity] Doku rengi okunamadý: " + ex.Message);
        }
        finally
        {
            RenderTexture.active = prev;
            RenderTexture.ReleaseTemporary(rt);
        }

        textureColorCache[mat] = result;
        return result;
    }

    private string DetectObjectColor(GameObject obj)
    {
        foreach (ColorOverride o in colorOverrides)
            if (o != null && !string.IsNullOrEmpty(o.objectName) &&
                string.Equals(o.objectName, obj.name, StringComparison.OrdinalIgnoreCase))
                return o.color;

        string byName = ColorFromWords(obj.name);
        if (byName != null) return byName;

        // Nesnenin en büyük (gövde) renderer'ý: kamyonda tekerlek yerine kasa okunur
        Renderer main = null;
        float bestVolume = -1f;
        foreach (Renderer r in obj.GetComponentsInChildren<Renderer>())
        {
            Vector3 s = r.bounds.size;
            float volume = s.x * s.y * s.z;
            if (volume > bestVolume) { bestVolume = volume; main = r; }
        }
        if (main == null) return "bilinmiyor";

        // sharedMaterial: .material her çaðrýda malzeme kopyasý üretir (bellek sýzýntýsý)
        Material mat = main.sharedMaterial;
        if (mat == null) return "bilinmiyor";

        // Dokulu malzemede _BaseColor çoðunlukla beyazdýr; gerçek rengi doku ortalamasýndan al
        Color tint = Color.white;
        if (mat.HasProperty("_BaseColor")) tint = mat.GetColor("_BaseColor");
        else if (mat.HasProperty("_Color")) tint = mat.GetColor("_Color");
        else
        {
            string byMatName = ColorFromWords(mat.name);
            return byMatName ?? "renkli";
        }

        Color? texAvg = AverageTextureColor(mat);
        return ClassifyColor(texAvg.HasValue ? texAvg.Value * tint : tint);
    }

    private string ClassifyColor(Color c)
    {
        Color.RGBToHSV(c, out float h, out float s, out float v);
        if (v < 0.2f) return "siyah";
        if (s < 0.15f) return v > 0.8f ? "beyaz" : "gri";

        float deg = h * 360f;
        if (deg < 15f || deg >= 345f) return v < 0.45f ? "kahverengi" : "kýrmýzý";
        if (deg < 40f) return v < 0.6f ? "kahverengi" : "turuncu";
        if (deg < 70f) return "sarý";
        if (deg < 170f) return "yeþil";
        if (deg < 260f) return "mavi";
        return "mor";
    }
}