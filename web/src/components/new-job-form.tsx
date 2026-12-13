"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Blankslate } from "@/components/blankslate";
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
      <div className="mt-6">
        <Blankslate icon="chip" title="A device is needed first">
          No paired devices found.{" "}
          <Link href="/pair" className="font-medium text-accent underline underline-offset-4">
            Pair a device
          </Link>{" "}
          first.
        </Blankslate>
      </div>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="box mt-6 flex max-w-[600px] flex-col gap-6">
      <div>
        <label htmlFor="device_id" className="block text-[14px] font-medium text-ink">
          Device
        </label>
        <select
          id="device_id"
          name="device_id"
          value={deviceId}
          onChange={(e) => setDeviceId(e.target.value)}
          className="field mt-1.5"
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
          className="field-file mt-1.5"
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
          className="field-file mt-1.5"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Class folder names must sort (numerically if all-numeric, else alphabetically) into the
          same order your model was trained with. This matches the default behavior of common
          training tools (e.g. PyTorch ImageFolder, Keras image_dataset_from_directory) — if your
          model used a custom class-index order, label accuracy will be wrong and this cannot be
          detected automatically.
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
          className="field mt-1.5"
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
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Check your model&apos;s source page (model card, README, or training repo) to find out
          which one it needs — this can&apos;t be detected automatically from the file.
        </p>
        {errors.preprocess_mode && (
          <p className="mt-1.5 text-[13px] text-mark">{errors.preprocess_mode}</p>
        )}
      </div>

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
          className="field tabular-nums mt-1.5"
        />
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
          className="field tabular-nums mt-1.5"
        />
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
          className="field tabular-nums mt-1.5"
        />
        <p className="mt-1.5 text-[13px] leading-[1.4] text-measure">
          Accepted as a percentage (e.g. 1 = 1.0% max accuracy drop vs fp32 baseline).
        </p>
        {errors.limits && <p className="mt-1.5 text-[13px] text-mark">{errors.limits}</p>}
      </div>

      {errors.form && <p className="text-[14px] text-mark">{errors.form}</p>}
      {statusText && <p className="text-[13px] text-measure">{statusText}</p>}

      <div>
        <button
          type="submit"
          disabled={submitting}
          className="btn"
        >
          {submitting ? "Measuring…" : "Measure"}
        </button>
      </div>
    </form>
  );
}
