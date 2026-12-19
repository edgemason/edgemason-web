"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Blankslate } from "@/components/blankslate";
import { ApiError, apiPostFile, createJob, listDevices } from "@/lib/api";
import type { DeviceSummary, PreprocessMode } from "@/lib/types";
import { useAuthReady } from "@/lib/use-auth-ready";

type FieldErrors = Partial<
  Record<"device" | "model" | "dataset" | "preprocess_mode" | "limits" | "form", string>
>;

const PREPROCESS: { value: PreprocessMode; name: string; usedBy: string }[] = [
  { value: "imagenet_meanstd", name: "Standard (ImageNet)", usedBy: "PyTorch, torchvision, timm, Keras DenseNet" },
  { value: "zero_to_one", name: "0 to 1", usedBy: "Your own model, not pretrained" },
  { value: "symmetric", name: "-1 to 1", usedBy: "Keras MobileNet v1/v2, Inception, Xception, NASNet" },
  { value: "caffe", name: "Caffe (BGR)", usedBy: "Keras ResNet v1, VGG16/19" },
  { value: "raw_0_255", name: "0 to 255", usedBy: "Keras EfficientNet, MobileNet v3, ConvNeXt" },
];

const PRESETS = [
  { name: "First run (easy limits)", latency: "1000", memory: "2000", drop: "10" },
  { name: "Standard", latency: "20", memory: "500", drop: "1" },
];

const CHOICE =
  "flex cursor-pointer items-start gap-3 rounded-2xl border border-rule bg-paper p-4 " +
  "has-[:checked]:border-accent has-[:checked]:bg-[#e8f0fe] has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent";

function Step({ n, title, done, children }: { n: number; title: string; done: boolean; children: ReactNode }) {
  return (
    <section className="box" aria-labelledby={`step-${n}`}>
      <div className="flex items-center gap-3">
        <span
          aria-hidden="true"
          className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[15px] font-medium ${
            done ? "bg-[#146c2e] text-paper" : "bg-[#d3e3fd] text-[#041e49]"
          }`}
        >
          {done ? "✓" : n}
        </span>
        <h2 id={`step-${n}`} className="text-[18px] font-medium">
          {title}
        </h2>
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

function More({ label, children }: { label: string; children: ReactNode }) {
  return (
    <details className="mt-3 text-[14px] leading-[1.5] text-measure">
      <summary className="cursor-pointer font-medium text-accent">{label}</summary>
      <div className="mt-2 rounded-2xl bg-paper p-4">{children}</div>
    </details>
  );
}

function FileDrop({
  id,
  accept,
  title,
  help,
  fileName,
  onFile,
}: {
  id: string;
  accept: string;
  title: string;
  help: string;
  fileName: string;
  onFile: (name: string) => void;
}) {
  return (
    <label
      htmlFor={id}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        const input = document.getElementById(id) as HTMLInputElement;
        const file = e.dataTransfer.files[0];
        if (!file || !file.name.toLowerCase().endsWith(accept)) return;
        input.files = e.dataTransfer.files;
        onFile(file.name);
      }}
      className={`relative flex min-h-36 cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed p-4 text-center has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent ${
        fileName ? "border-[#146c2e] bg-[#eefaf1]" : "border-[#a8c7fa] bg-paper hover:bg-tint"
      }`}
    >
      <span className="text-[16px] font-medium text-ink">{title}</span>
      <span className="mt-1 text-[13px] leading-[1.4] text-measure">{help}</span>
      <span className={`mt-3 max-w-full truncate text-[14px] font-medium ${fileName ? "text-ink" : "text-accent"}`}>
        {fileName || "Choose or drop a file"}
      </span>
      <input
        id={id}
        name={id}
        type="file"
        accept={accept}
        required
        className="sr-only"
        onChange={(e) => onFile(e.target.files?.[0]?.name ?? "")}
      />
    </label>
  );
}

function fileKey(file: File): string {
  return `${file.name}:${file.size}:${file.lastModified}`;
}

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
  const [modelName, setModelName] = useState("");
  const [datasetName, setDatasetName] = useState("");
  const idempotencyKeyRef = useRef<string | null>(null);
  const modelUploadRef = useRef<{ fileKey: string; uploadId: string } | null>(null);
  const datasetUploadRef = useRef<{ fileKey: string; uploadId: string } | null>(null);
  const authReady = useAuthReady();

  useEffect(() => {
    idempotencyKeyRef.current = null;
  }, [deviceId, preprocessMode, limitLatencyMs, limitMemoryMb, limitAccuracyDropPct, modelName, datasetName]);

  useEffect(() => {
    if (!authReady) return;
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
  }, [preselectedDevice, authReady]);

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
      const mKey = fileKey(modelFile);
      let modelUploadId: string;
      if (modelUploadRef.current?.fileKey === mKey) {
        modelUploadId = modelUploadRef.current.uploadId;
      } else {
        setStatusText("Uploading ONNX model…");
        try {
          const res = await apiPostFile("/api/v1/uploads/model", modelFile);
          modelUploadId = res.upload_id;
          modelUploadRef.current = { fileKey: mKey, uploadId: modelUploadId };
        } catch (err) {
          setErrors({
            model: err instanceof Error ? err.message : "Model upload failed",
          });
          setSubmitting(false);
          setStatusText(null);
          return;
        }
      }

      const dKey = fileKey(datasetFile);
      let datasetUploadId: string;
      if (datasetUploadRef.current?.fileKey === dKey) {
        datasetUploadId = datasetUploadRef.current.uploadId;
      } else {
        setStatusText("Uploading dataset ZIP…");
        try {
          const res = await apiPostFile("/api/v1/uploads/dataset", datasetFile);
          datasetUploadId = res.upload_id;
          datasetUploadRef.current = { fileKey: dKey, uploadId: datasetUploadId };
        } catch (err) {
          setErrors({
            dataset: err instanceof Error ? err.message : "Dataset upload failed",
          });
          setSubmitting(false);
          setStatusText(null);
          return;
        }
      }

      setStatusText("Creating measurement job…");
      try {
        if (!idempotencyKeyRef.current) {
          idempotencyKeyRef.current = crypto.randomUUID();
        }
        const created = await createJob(
          {
            device_id: Number(deviceId),
            model_upload_id: modelUploadId,
            dataset_upload_id: datasetUploadId,
            limit_latency_ms: latencyNum,
            limit_memory_mb: memoryNum,
            limit_accuracy_drop: accDropFrac,
            preprocess_mode: preprocessMode,
          },
          idempotencyKeyRef.current,
        );
        router.push(`/jobs/${created.job_id}`);
      } catch (err) {
        if (err instanceof ApiError && err.code === "upload_not_found") {
          modelUploadRef.current = null;
          datasetUploadRef.current = null;
        }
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
    return <p className="py-6 text-center text-[14px] text-measure">Loading your devices…</p>;
  }

  if (devices === null) {
    return <p className="box mt-6 text-center text-[14px] text-mark">{errors.form}</p>;
  }

  if (devices !== null && devices.length === 0) {
    return (
      <div className="mt-6">
        <Blankslate icon="chip" title="Connect a Raspberry Pi first">
          Your model is tested on your own Pi.{" "}
          <Link href="/pair" className="font-medium text-accent underline underline-offset-4">
            Pair a device
          </Link>
        </Blankslate>
      </div>
    );
  }

  const limitsDone = [limitLatencyMs, limitMemoryMb, limitAccuracyDropPct].every((v) => v !== "");

  return (
    <form onSubmit={handleSubmit} className="mt-8 flex flex-col gap-4">
      <Step n={1} title="Choose your Raspberry Pi" done={Boolean(deviceId)}>
        <div role="radiogroup" aria-labelledby="step-1" className="grid gap-3 sm:grid-cols-2">
          {devices?.map((dev) => (
            <label key={dev.id} className={CHOICE}>
              <input
                type="radio"
                name="device_id"
                value={dev.id}
                checked={deviceId === String(dev.id)}
                onChange={(e) => setDeviceId(e.target.value)}
                className="mt-1 accent-[#0b57d0]"
              />
              <span className="min-w-0">
                <span className="block truncate text-[15px] font-medium text-ink">{dev.name}</span>
                <span className="block text-[13px] text-measure">Device #{dev.id}</span>
              </span>
            </label>
          ))}
        </div>
        {errors.device && <p className="mt-2 text-[13px] text-mark">{errors.device}</p>}
      </Step>

      <Step n={2} title="Add your files" done={Boolean(modelName && datasetName)}>
        <div className="grid gap-3 sm:grid-cols-2">
          <FileDrop
            id="model"
            accept=".onnx"
            title="Your model"
            help="An .onnx image classification model"
            fileName={modelName}
            onFile={(name) => {
              setModelName(name);
              modelUploadRef.current = null;
            }}
          />
          <FileDrop
            id="dataset"
            accept=".zip"
            title="Example images"
            help="A .zip with calibration/ and eval/ folders"
            fileName={datasetName}
            onFile={(name) => {
              setDatasetName(name);
              datasetUploadRef.current = null;
            }}
          />
        </div>
        {errors.model && <p className="mt-2 text-[13px] text-mark">{errors.model}</p>}
        {errors.dataset && <p className="mt-2 text-[13px] text-mark">{errors.dataset}</p>}
        <More label="How should the ZIP be arranged?">
          <pre className="overflow-x-auto font-mono text-[13px] leading-[1.6] text-ink">{`images.zip
├── calibration/     used to shrink the model (at least 100 images)
│   ├── cat/
│   └── dog/
└── eval/            used to check accuracy
    ├── cat/
    └── dog/`}</pre>
          <p className="mt-3">
            One folder per class, with the same names in both. The names must sort (by number if all
            are numbers, otherwise A to Z) into the order your model was trained with, as PyTorch
            ImageFolder and Keras do. A custom class order gives wrong accuracy and cannot be
            detected.
          </p>
          <p className="mt-2">
            To notice an accuracy drop of about 1 point, use a few thousand eval images. With 3,000,
            scores already vary by about ±0.9 points by chance.
          </p>
        </More>
      </Step>

      <Step n={3} title="How were images prepared in training?" done={Boolean(preprocessMode)}>
        <p className="mb-3 text-[14px] leading-[1.5] text-measure">
          Not sure? Keep <span className="font-medium text-ink">Standard</span>. A wrong choice shows
          no error, only lower accuracy.
        </p>
        <div role="radiogroup" aria-labelledby="step-3" className="grid gap-3 sm:grid-cols-2">
          {PREPROCESS.map((mode) => (
            <label key={mode.value} className={CHOICE}>
              <input
                type="radio"
                name="preprocess_mode"
                value={mode.value}
                checked={preprocessMode === mode.value}
                onChange={() => setPreprocessMode(mode.value)}
                className="mt-1 accent-[#0b57d0]"
              />
              <span>
                <span className="block text-[15px] font-medium text-ink">{mode.name}</span>
                <span className="block text-[13px] leading-[1.4] text-measure">{mode.usedBy}</span>
              </span>
            </label>
          ))}
        </div>
        {errors.preprocess_mode && <p className="mt-2 text-[13px] text-mark">{errors.preprocess_mode}</p>}
        <More label="Help me choose">
          <p>Look for these clues in the model card, README or training code:</p>
          <ul className="mt-2 ml-4 list-disc">
            <li>
              <code>Normalize(mean=[0.485,...], std=[0.229,...])</code> → Standard
            </li>
            <li>
              <code>preprocess_input</code> with <code>mode=&apos;torch&apos;</code> → Standard;{" "}
              <code>&apos;tf&apos;</code> → -1 to 1; <code>&apos;caffe&apos;</code> or BGR → Caffe
            </li>
            <li>Output scaled to -1 to 1 → -1 to 1</li>
            <li>
              A <code>Rescaling</code> or <code>Normalization</code> layer inside the model → 0 to 255
            </li>
            <li>Trained from scratch and none of the above → 0 to 1</li>
          </ul>
          <p className="mt-2">
            Fine-tuned a pretrained model? Use the same choice as the original model, even if you
            retrained every layer. Fully custom model? Use what your own training code did.
          </p>
        </More>
      </Step>

      <Step n={4} title="Set your limits" done={limitsDone}>
        <div className="mb-4 flex flex-wrap gap-2">
          {PRESETS.map((preset) => {
            const active =
              limitLatencyMs === preset.latency &&
              limitMemoryMb === preset.memory &&
              limitAccuracyDropPct === preset.drop;
            return (
              <button
                key={preset.name}
                type="button"
                aria-pressed={active}
                onClick={() => {
                  setLimitLatencyMs(preset.latency);
                  setLimitMemoryMb(preset.memory);
                  setLimitAccuracyDropPct(preset.drop);
                }}
                className={`cursor-pointer rounded-full border px-4 py-1.5 text-[14px] font-medium ${
                  active ? "border-accent bg-[#c2e7ff] text-[#001d35]" : "border-rule bg-paper text-accent"
                }`}
              >
                {preset.name}
              </button>
            );
          })}
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          {[
            {
              id: "limit_latency_ms",
              title: "Speed",
              unit: "ms per image, at most",
              value: limitLatencyMs,
              set: setLimitLatencyMs,
              min: 1,
              step: "any",
            },
            {
              id: "limit_memory_mb",
              title: "Memory",
              unit: "MB, at most",
              value: limitMemoryMb,
              set: setLimitMemoryMb,
              min: 1,
              step: "any",
            },
            {
              id: "limit_accuracy_drop_pct",
              title: "Accuracy loss",
              unit: "points, at most",
              value: limitAccuracyDropPct,
              set: setLimitAccuracyDropPct,
              min: 0,
              step: "0.1",
            },
          ].map((field) => (
            <label key={field.id} htmlFor={field.id} className="rounded-2xl border border-rule bg-paper p-4">
              <span className="block text-[15px] font-medium text-ink">{field.title}</span>
              <input
                id={field.id}
                name={field.id}
                type="number"
                min={field.min}
                step={field.step}
                required
                value={field.value}
                onChange={(e) => field.set(e.target.value)}
                className="field tabular-nums mt-2 !text-[22px] font-medium"
              />
              <span className="mt-1 block text-[13px] text-measure">{field.unit}</span>
            </label>
          ))}
        </div>
        {errors.limits && <p className="mt-2 text-[13px] text-mark">{errors.limits}</p>}
        <More label="What do these mean?">
          <ul className="ml-4 list-disc">
            <li>
              <span className="font-medium text-ink">Speed:</span> the middle time to run one image
              on your Pi, over 100 runs. Image loading is not counted.
            </li>
            <li>
              <span className="font-medium text-ink">Memory:</span> peak memory of the whole test
              program (Python, ONNX Runtime and model). The runtime alone takes tens of MB.
            </li>
            <li>
              <span className="font-medium text-ink">Accuracy loss:</span> percentage points below
              the original. 1 point means 60% may drop to 59%.
            </li>
          </ul>
          <p className="mt-2">
            First time? Use easy limits, see what your original model scores, then tighten them.
          </p>
        </More>
      </Step>

      <div className="flex flex-col items-center gap-3 pt-2">
        {errors.form && <p className="text-[14px] text-mark">{errors.form}</p>}
        <button type="submit" disabled={submitting} className="btn !px-10 !py-3 !text-[16px]">
          {submitting ? "Working…" : "Start testing"}
        </button>
        <p className="text-[13px] text-measure" role="status">
          {statusText ?? "Keep your Pi switched on and connected while it runs."}
        </p>
      </div>
    </form>
  );
}
