"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError, apiPostFile, createJob, listDevices } from "@/lib/api";
import type { DeviceSummary, PreprocessMode } from "@/lib/types";

type FieldErrors = Partial<
  Record<"device" | "model" | "dataset" | "preprocess_mode" | "limits" | "form", string>
>;

export function NewJobForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const preselectedDevice = searchParams.get("device");

  const [devices, setDevices] = useState<DeviceSummary[] | null>(null);
  const [deviceId, setDeviceId] = useState<string>("");
  const [preprocessMode, setPreprocessMode] = useState<PreprocessMode>("imagenet_meanstd");
  const [limitLatencyMs, setLimitLatencyMs] = useState<string>("20");
  const [limitMemoryMb, setLimitMemoryMb] = useState<string>("500");
  const [limitAccuracyDropPct, setLimitAccuracyDropPct] = useState<string>("1");
  const [submitting, setSubmitting] = useState(false);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [errors, setErrors] = useState<FieldErrors>({});

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const data = await listDevices();
        if (cancelled) return;
        setDevices(data.devices);
        if (data.devices.length > 0) {
          const matched =
            preselectedDevice &&
            data.devices.find((d) => String(d.id) === preselectedDevice);
          setDeviceId(String(matched ? matched.id : data.devices[0].id));
        }
      } catch (err) {
        if (!cancelled) {
          setErrors({
            form: err instanceof Error ? err.message : "Failed to load devices",
          });
        }
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [preselectedDevice]);

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setErrors({});
    setStatusText(null);

    const form = e.currentTarget;
    const modelInput = form.elements.namedItem("model") as HTMLInputElement | null;
    const datasetInput = form.elements.namedItem("dataset") as HTMLInputElement | null;
    const modelFile = modelInput?.files?.[0];
    const datasetFile = datasetInput?.files?.[0];

    if (!deviceId) {
      setErrors({ device: "Select a paired device." });
      return;
    }
    if (!modelFile) {
      setErrors({ model: "Choose an .onnx model file." });
      return;
    }
    if (!datasetFile) {
      setErrors({ dataset: "Choose a .zip dataset archive." });
      return;
    }

    const latencyNum = Number(limitLatencyMs);
    const memoryNum = Number(limitMemoryMb);
    const accDropFrac = Number(limitAccuracyDropPct) / 100;
    if (!Number.isFinite(latencyNum) || latencyNum <= 0 || !Number.isFinite(memoryNum) || memoryNum <= 0 || !Number.isFinite(accDropFrac) || accDropFrac < 0) {
      setErrors({ limits: "Enter valid positive numbers for latency, memory, and accuracy drop." });
      return;
    }

    setSubmitting(true);
    try {
      setStatusText("Uploading ONNX model…");
      let modelUploadId: string;
      try {
        const res = await apiPostFile("/api/v1/uploads/model", modelFile);
        modelUploadId = res.upload_id;
      } catch (err) {
        setErrors({
          model: err instanceof Error ? err.message : "Model upload failed",
        });
        setSubmitting(false);
        setStatusText(null);
        return;
      }

      setStatusText("Uploading dataset ZIP…");
      let datasetUploadId: string;
      try {
        const res = await apiPostFile("/api/v1/uploads/dataset", datasetFile);
        datasetUploadId = res.upload_id;
      } catch (err) {
        setErrors({
          dataset: err instanceof Error ? err.message : "Dataset upload failed",
        });
        setSubmitting(false);
        setStatusText(null);
        return;
      }

      setStatusText("Creating measurement job…");
      try {
        const created = await createJob({
          device_id: Number(deviceId),
          model_upload_id: modelUploadId,
          dataset_upload_id: datasetUploadId,
          limit_latency_ms: latencyNum,
          limit_memory_mb: memoryNum,
          limit_accuracy_drop: accDropFrac,
          preprocess_mode: preprocessMode,
        });
        router.push(`/jobs/${created.job_id}`);
      } catch (err) {
        if (err instanceof ApiError && err.code === "invalid_preprocess_mode") {
          setErrors({ preprocess_mode: err.message });
        } else {
          setErrors({
            form: err instanceof Error ? err.message : "Failed to create job",
          });
        }
        setSubmitting(false);
        setStatusText(null);
      }
    } catch (err) {
      setErrors({
        form: err instanceof Error ? err.message : "Unexpected error",
      });
      setSubmitting(false);
      setStatusText(null);
    }
  }

  if (devices === null && !errors.form) {
    return <p className="py-6 text-[14px] text-measure">Loading paired devices…</p>;
  }

  if (devices !== null && devices.length === 0) {
    return (
      <p className="py-6 text-[16px] text-ink">
        No paired devices found.{" "}
        <Link href="/pair" className="text-mark underline decoration-mark underline-offset-4">
          Pair a device
        </Link>{" "}
        first.
      </p>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="mt-6 flex max-w-[540px] flex-col gap-6">
      <div>
        <label htmlFor="device_id" className="block text-[14px] font-medium text-ink">
          Device
        </label>
        <select
          id="device_id"
          name="device_id"
          value={deviceId}
          onChange={(e) => setDeviceId(e.target.value)}
          className="mt-1.5 w-full border border-rule bg-paper px-3 py-2 text-[15px] text-ink"
        >
          {devices?.map((dev) => (
            <option key={dev.id} value={dev.id}>
              {dev.name} (#{dev.id})
            </option>
          ))}
        </select>
        {errors.device && <p className="mt-1.5 text-[13px] text-mark">{errors.device}</p>}
      </div>

      <div>
        <label htmlFor="model" className="block text-[14px] font-medium text-ink">
          Model (.onnx)
        </label>
        <input
          id="model"
          name="model"
          type="file"
          accept=".onnx"
          required
          className="mt-1.5 block w-full border-b border-rule py-1.5 text-[14px] text-ink"
        />
        {errors.model && <p className="mt-1.5 text-[13px] text-mark">{errors.model}</p>}
      </div>

      <div>
        <label htmlFor="dataset" className="block text-[14px] font-medium text-ink">
          Dataset (.zip, with calibration/ and eval/)
        </label>
        <input
          id="dataset"
          name="dataset"
          type="file"
          accept=".zip"
          required
          className="mt-1.5 block w-full border-b border-rule py-1.5 text-[14px] text-ink"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Class folder names must sort (numerically if all-numeric, else alphabetically) into the
          same order your model was trained with. This matches the default behavior of common
          training tools (e.g. PyTorch ImageFolder, Keras image_dataset_from_directory) — if your
          model used a custom class-index order, label accuracy will be wrong and this cannot be
          detected automatically.
        </p>
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Use at least a few thousand eval images if you want to detect accuracy drops of about 1
          point — with 3,000 images, scores already vary by roughly ±0.9 points just by chance.
        </p>
        {errors.dataset && <p className="mt-1.5 text-[13px] text-mark">{errors.dataset}</p>}
      </div>

      <div>
        <label htmlFor="preprocess_mode" className="block text-[14px] font-medium text-ink">
          Preprocessing
        </label>
        <select
          id="preprocess_mode"
          name="preprocess_mode"
          value={preprocessMode}
          onChange={(e) => setPreprocessMode(e.target.value as PreprocessMode)}
          className="mt-1.5 w-full border border-rule bg-paper px-3 py-2 text-[15px] text-ink"
        >
          <option value="imagenet_meanstd">
            ImageNet mean/std — PyTorch/torchvision/timm models, Keras DenseNet (default)
          </option>
          <option value="zero_to_one">
            Plain [0,1] — custom-trained models, no ImageNet pretraining
          </option>
          <option value="symmetric">
            Symmetric [-1,1] — Keras MobileNet v1/v2, Inception v3, Xception, NASNet
          </option>
          <option value="caffe">
            Caffe (BGR, mean-subtracted) — Keras ResNet50/101/152 v1, VGG16/19
          </option>
          <option value="raw_0_255">
            Raw [0,255] — Keras EfficientNet, EfficientNetV2, MobileNet v3, ConvNeXt
          </option>
        </select>
        <p className="mt-1.5 text-[13px] leading-[1.4] text-ink font-medium">
          Picking the wrong one won&apos;t show an error — the job will just quietly report lower
          accuracy than the model actually has. This can&apos;t be detected from the file; it has
          to match how the model was actually trained.
        </p>
        <p className="mt-1 text-[13px] leading-[1.4] text-measure">
          <span className="font-medium text-ink">Fine-tuned / transfer-learning from a
          pretrained model</span> (ResNet, VGG, MobileNet, EfficientNet, etc.): use the{" "}
          <span className="italic">same</span> mode that base architecture always required.
          Fine-tuning only continues training weights that already expect a specific input
          format — it doesn&apos;t reset that expectation, even if you retrained every layer.
        </p>
        <p className="mt-1 text-[13px] leading-[1.4] text-measure">
          <span className="font-medium text-ink">Fully custom, trained from scratch</span> (no
          pretrained weights at all): there&apos;s no public convention to look up — check your{" "}
          <span className="italic">own</span> training code for whatever normalization you
          applied to images before training (e.g. did you divide by 255? subtract a mean?). Use
          that same one here.
        </p>
        <p className="mt-1 text-[13px] leading-[1.4] text-measure">
          By default this is set to the ImageNet mean/std procedure, since that&apos;s what most
          current pretrained models expect — but if your model is fully custom and used a
          different convention while training, change it before submitting.
        </p>
        <p className="mt-1 text-[13px] leading-[1.4] text-measure">
          How to find out: search for &quot;&lt;your model&gt; preprocessing&quot; or paste your
          model&apos;s name/source into an LLM and ask which input format it expects. Look for
          these clues in the model card, README, or training code:
        </p>
        <ul className="mt-1 ml-4 list-disc text-[13px] leading-[1.5] text-measure">
          <li>
            <code>Normalize(mean=[0.485,...], std=[0.229,...])</code> or similar → ImageNet
            mean/std
          </li>
          <li>output scaled to <code>[-1, 1]</code> → Symmetric</li>
          <li>
            <code>preprocess_input</code> with <code>mode=&apos;caffe&apos;</code>, or mentions of
            BGR / channel order → Caffe
          </li>
          <li>
            <code>preprocess_input</code> with <code>mode=&apos;tf&apos;</code> → Symmetric;{" "}
            <code>mode=&apos;torch&apos;</code> → ImageNet mean/std
          </li>
          <li>
            a <code>Rescaling</code>/<code>Normalization</code> layer built into the model itself
            → Raw [0,255] (don&apos;t normalize again — the model already does it)
          </li>
          <li>nothing above applies, fully custom-trained → Plain [0,1]</li>
        </ul>
        {errors.preprocess_mode && (
          <p className="mt-1.5 text-[13px] text-mark">{errors.preprocess_mode}</p>
        )}
      </div>

      <p className="text-[13px] leading-[1.4] text-measure">
        <span className="font-medium text-ink">Not sure what limits to set?</span> Start loose
        (e.g. latency 1000 ms, memory 2000 MB, drop 10%), check the fp32 baseline numbers your
        device reports, then tighten them in a second run.
      </p>

      <div>
        <label htmlFor="limit_latency_ms" className="block text-[14px] font-medium text-ink">
          Max latency (ms)
        </label>
        <input
          id="limit_latency_ms"
          name="limit_latency_ms"
          type="number"
          min={1}
          required
          value={limitLatencyMs}
          onChange={(e) => setLimitLatencyMs(e.target.value)}
          className="tabular-nums mt-1.5 w-full border-b border-rule bg-paper py-1.5 text-[15px] text-ink"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Typical (median) time to run one image through the model on your device, over 100 runs
          after a warm-up. Image loading isn&apos;t counted. A hot or under-powered device will
          report slower times.
        </p>
      </div>

      <div>
        <label htmlFor="limit_memory_mb" className="block text-[14px] font-medium text-ink">
          Max memory (MB)
        </label>
        <input
          id="limit_memory_mb"
          name="limit_memory_mb"
          type="number"
          min={1}
          required
          value={limitMemoryMb}
          onChange={(e) => setLimitMemoryMb(e.target.value)}
          className="tabular-nums mt-1.5 w-full border-b border-rule bg-paper py-1.5 text-[15px] text-ink"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Peak memory of the whole test program on your device — Python, ONNX Runtime and the
          model together — not just the model file size. The runtime alone takes tens of MB, so a
          limit near your model&apos;s file size will reject every candidate.
        </p>
      </div>

      <div>
        <label htmlFor="limit_accuracy_drop_pct" className="block text-[14px] font-medium text-ink">
          Max accuracy drop (%)
        </label>
        <input
          id="limit_accuracy_drop_pct"
          name="limit_accuracy_drop_pct"
          type="number"
          min={0}
          step="0.1"
          required
          value={limitAccuracyDropPct}
          onChange={(e) => setLimitAccuracyDropPct(e.target.value)}
          className="tabular-nums mt-1.5 w-full border-b border-rule bg-paper py-1.5 text-[15px] text-ink"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          In percentage points vs the fp32 baseline: 1 means a model scoring 60.0% may drop to
          59.0%, not to 60.0% × 0.99.
        </p>
        {errors.limits && <p className="mt-1.5 text-[13px] text-mark">{errors.limits}</p>}
      </div>

      {errors.form && <p className="text-[14px] text-mark">{errors.form}</p>}
      {statusText && <p className="text-[13px] text-measure">{statusText}</p>}

      <div>
        <button
          type="submit"
          disabled={submitting}
          className="border border-ink bg-ink px-5 py-2 text-[14px] font-medium text-paper disabled:opacity-50"
        >
          {submitting ? "Measuring…" : "Measure"}
        </button>
      </div>
    </form>
  );
}
