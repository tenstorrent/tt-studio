// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Controller, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import * as z from "zod";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { FormInputMessage } from "@tenstorrent/vesper/form-input-message";
import { Spinner } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { Select } from "@tenstorrent/vesper/select";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  fetchTrainingCatalogFull,
  fetchCustomDatasets,
  fetchCustomDatasetContent,
  createTrainingJob,
  CUSTOM_DATASET_LOADER,
  MAX_TRAINING_SEED,
  type CatalogEntry,
  type CustomDataset,
} from "@/src/api/trainingApi";
import {
  parseDatasetFile,
  buildSampledPreview,
  deriveColumns,
  estimateRowTokenLengths,
  inferColumnMapping,
  MAX_ROWS_FOR_TOKEN_ESTIMATE,
  type DatasetRow,
} from "@/src/components/training/datasetPreview";
import { FINE_TUNE_TOUR_ID } from "@/src/components/tour/tours/fineTuneModel";
import { useTour } from "@/src/hooks/useTour";

// Prefix marking custom datasets in the shared dropdown, so we can tell them
// apart at submit time and send the custom-dataset contract.
const CUSTOM_DATASET_PREFIX = "custom:";

// A select item can't have an empty-string value, so the "no eval dataset"
// choice uses this sentinel and is mapped back to "" in the form.
const EVAL_DATASET_NONE = "__none__";

// Prompt templates the custom-dataset loader supports. No API lists these, so
// keep in sync with blacksmith's custom_dataset_utils.py. `key` is the field the
// server reads from each row; the user maps it to a column in their dataset.
const DATASET_TEMPLATES = [
  {
    id: "alpaca",
    label: "Alpaca",
    fields: [
      { key: "instruction", required: true },
      { key: "input", required: false },
      { key: "output", required: true },
    ],
  },
] as const;

const DEFAULT_TEMPLATE = DATASET_TEMPLATES[0].id;

// Fixed Alpaca wrapper text (mirrors blacksmith's alpaca template) so the token
// estimate counts template boilerplate, not just the field values.
const ALPACA_HEADER_WITH_INPUT =
  "Below is an instruction that describes a task, paired with an input that provides further context. Write a response that appropriately completes the request.";
const ALPACA_HEADER_NO_INPUT =
  "Below is an instruction that describes a task. Write a response that appropriately completes the request.";

// Render a row as the full prompt a template produces, for the token estimate.
// Unknown templates fall back to concatenating the field values.
function renderTemplatePrompt(
  templateId: string,
  fields: Record<string, string>
): string {
  if (templateId === "alpaca") {
    const instruction = fields.instruction ?? "";
    const input = fields.input ?? "";
    const output = fields.output ?? "";
    const header = input.trim()
      ? ALPACA_HEADER_WITH_INPUT
      : ALPACA_HEADER_NO_INPUT;
    const inputBlock = input.trim() ? `\n\n### Input:\n${input}` : "";
    return `${header}\n\n### Instruction:\n${instruction}${inputBlock}\n\n### Response:\n${output}`;
  }
  return Object.values(fields).join(" ");
}

// https://github.com/tenstorrent/tt-blacksmith/blob/main/blacksmith/experiments/torch/gemma/single_chip/gemma_sst2.yaml
const formSchema = z.object({
  model: z.string().min(1, "Select a model"),
  dataset: z.string().min(1, "Select a dataset"),
  // Optional evaluation/validation dataset (custom datasets only). Empty = none.
  eval_dataset: z.string().default(""),
  template: z.string().default(DEFAULT_TEMPLATE),
  column_mapping: z
    .array(z.object({ value: z.string().default("") }))
    .default([]),
  learning_rate: z.coerce.number().positive().default(6e-5),
  batch_size: z.coerce.number().int().positive().default(8),
  num_epochs: z.coerce.number().int().positive().default(1),
  max_length: z.coerce.number().int().positive().default(128),
  seed: z.coerce
    .number()
    .int("Seed must be a whole number")
    .nonnegative("Seed must be 0 or greater")
    .lt(MAX_TRAINING_SEED, `Seed must be below ${MAX_TRAINING_SEED}`)
    .default(0),
  max_steps: z.coerce.number().int().nonnegative().default(100),
  lora_rank: z.coerce.number().int().positive().default(4),
  lora_alpha: z.coerce.number().int().positive().default(8),
  lora_target_modules: z.string().default("q_proj,v_proj"),
  // Unlike the other frequencies, 0 is not a valid logging frequency: the
  // container feeds this straight into `MetricsConfig.steps_freq`, which is
  // `Field(ge=1)`, and the metrics callback uses it as a modulo divisor.
  steps_freq: z.coerce
    .number()
    .int()
    .positive("Logging frequency must be at least 1")
    .default(10),
  val_steps_freq: z.coerce.number().int().nonnegative().default(25),
  save_interval: z.coerce.number().int().nonnegative().default(25),
});

type FormValues = z.infer<typeof formSchema>;

/** A labelled form control with an optional hint and a validation message. */
function Field({
  label,
  optional,
  hint,
  error,
  className,
  children,
}: {
  label: ReactNode;
  optional?: boolean;
  hint?: ReactNode;
  error?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <label className={"flex flex-col gap-vesper-2 " + (className ?? "")}>
      <Typography
        as="span"
        variant="label-sm"
        className="text-vesper-text-secondary"
      >
        {label}
        {optional && (
          <span className="text-vesper-text-tertiary"> (optional)</span>
        )}
      </Typography>
      {children}
      {hint && (
        <Typography
          as="span"
          variant="copy-xs"
          className="text-vesper-text-tertiary"
        >
          {hint}
        </Typography>
      )}
      {error && <FormInputMessage variant="error">{error}</FormInputMessage>}
    </label>
  );
}

function Section({
  title,
  children,
  ...rest
}: {
  title: string;
  children: ReactNode;
  "data-tour"?: string;
}) {
  return (
    <section className="flex flex-col gap-vesper-3" {...rest}>
      <Typography
        as="h3"
        variant="label-md"
        className="text-vesper-text-primary"
      >
        {title}
      </Typography>
      {children}
    </section>
  );
}

interface TrainingConfigDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onJobCreated: () => void;
}

export function NewJobModal({
  open,
  onOpenChange,
  onJobCreated,
}: TrainingConfigDialogProps) {
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [datasets, setDatasets] = useState<CatalogEntry[]>([]);
  const [customDatasets, setCustomDatasets] = useState<CustomDataset[]>([]);
  const [device, setDevice] = useState<string | undefined>(undefined);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // While the fine-tune tour is driving this dialog, ignore outside clicks and
  // Escape so stepping through the tour does not dismiss it.
  const { run: tourRun, activeTourId } = useTour();
  const isFineTuneTour = tourRun && activeTourId === FINE_TUNE_TOUR_ID;

  const form = useForm<FormValues>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      model: "",
      dataset: "",
      eval_dataset: "",
      template: DEFAULT_TEMPLATE,
      column_mapping: [],
      learning_rate: 6e-5,
      batch_size: 8,
      num_epochs: 1,
      max_length: 128,
      seed: 0,
      max_steps: 100,
      lora_rank: 4,
      lora_alpha: 8,
      lora_target_modules: "q_proj,v_proj",
      steps_freq: 10,
      val_steps_freq: 25,
      save_interval: 25,
    },
  });

  useEffect(() => {
    if (!open) return;
    setCatalogLoading(true);
    Promise.all([fetchTrainingCatalogFull(), fetchCustomDatasets()])
      .then(
        ([
          { models, datasets: datasetEntries, device: catalogDevice },
          custom,
        ]) => {
          setCatalog(models);
          setDatasets(datasetEntries);
          setCustomDatasets(custom);
          setDevice(catalogDevice);
        }
      )
      .catch(() =>
        addToast({
          variant: "danger",
          content: "Failed to load fine-tuning catalog",
        })
      )
      .finally(() => setCatalogLoading(false));
  }, [open]);

  // Reset the dataset selection whenever the model changes so the user must
  // (re)choose a dataset that is valid for the newly selected model.
  const selectedModel = form.watch("model");
  useEffect(() => {
    form.setValue("dataset", "");
  }, [selectedModel, form]);

  const selectedDataset = form.watch("dataset");
  const isCustomDataset = selectedDataset.startsWith(CUSTOM_DATASET_PREFIX);

  // Clear the eval dataset whenever the train dataset changes: the eval split is
  // only valid for custom datasets and must differ from the chosen train file.
  useEffect(() => {
    form.setValue("eval_dataset", "");
  }, [selectedDataset, form]);

  // Custom datasets available as an eval split — every uploaded dataset except
  // the one already chosen as the train set.
  const selectedTrainCustomId = isCustomDataset
    ? selectedDataset.slice(CUSTOM_DATASET_PREFIX.length)
    : "";
  const evalDatasetOptions = customDatasets.filter(
    (ds) => ds.id !== selectedTrainCustomId
  );

  const selectedTemplate = form.watch("template");
  const templateFields = useMemo(
    () =>
      DATASET_TEMPLATES.find((t) => t.id === selectedTemplate)?.fields ?? [],
    [selectedTemplate]
  );

  // Sample of the selected custom dataset, used to warn before submit when
  // examples exceed max_length (the trainer silently drops over-length rows).
  const [datasetSampleRows, setDatasetSampleRows] = useState<DatasetRow[]>([]);
  // Column names seen in the sample, and whether the sample is only a leading
  // slice of a large file (in which case its row count says nothing useful).
  const [datasetColumns, setDatasetColumns] = useState<string[]>([]);
  const [datasetSampled, setDatasetSampled] = useState(false);
  // Number inputs report edits as strings, so coerce before comparing lengths.
  const maxLength = Number(form.watch("max_length"));
  const seedChanged = Number(form.watch("seed")) !== 0;
  const columnMapping = form.watch("column_mapping");

  useEffect(() => {
    if (!open || !isCustomDataset) {
      setDatasetSampleRows([]);
      setDatasetColumns([]);
      setDatasetSampled(false);
      return;
    }
    const datasetId = selectedDataset.slice(CUSTOM_DATASET_PREFIX.length);
    let cancelled = false;
    fetchCustomDatasetContent(datasetId)
      .then(({ text, sampled }) => {
        if (cancelled) return;
        // Extract up to the estimate cap (not the preview default of 50) so the
        // sampled path still gives a representative sample for the token warning.
        const preview = sampled
          ? buildSampledPreview(text, MAX_ROWS_FOR_TOKEN_ESTIMATE)
          : parseDatasetFile(text);
        setDatasetSampleRows(preview.rows);
        setDatasetColumns(deriveColumns(preview.rows));
        setDatasetSampled(sampled);
      })
      // Best-effort: a fetch/parse failure just skips the warning.
      .catch(() => {
        if (!cancelled) {
          setDatasetSampleRows([]);
          setDatasetColumns([]);
          setDatasetSampled(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, isCustomDataset, selectedDataset]);

  // Pre-fill the column mapping from the dataset's own columns (e.g. a
  // prompt/completion file maps to instruction/output) whenever the dataset or
  // template changes. Same-named columns need no mapping and stay blank.
  useEffect(() => {
    if (!isCustomDataset) return;
    const fields =
      DATASET_TEMPLATES.find((t) => t.id === selectedTemplate)?.fields ?? [];
    const inferred = inferColumnMapping(
      datasetColumns,
      fields.map((f) => f.key)
    );
    form.setValue(
      "column_mapping",
      fields.map((f) => ({ value: inferred[f.key] ?? "" }))
    );
  }, [datasetColumns, selectedTemplate, isCustomDataset, form]);

  // Template fields that neither exist as a column nor could be inferred.
  const unresolvedRequiredFields = useMemo(() => {
    if (!isCustomDataset || datasetColumns.length === 0) return [];
    const present = new Set(datasetColumns);
    return templateFields
      .filter((f, i) => {
        if (!f.required) return false;
        const mapped = (columnMapping[i]?.value ?? "").trim();
        return mapped ? !present.has(mapped) : !present.has(f.key);
      })
      .map((f) => f.key);
  }, [isCustomDataset, datasetColumns, templateFields, columnMapping]);

  // Optimizer steps this run will take (floor(rows / batch) * epochs, capped by
  // Max Steps). Metrics, validation and checkpoints only fire on steps divisible
  // by their frequency, so anything above this total never fires. The backend
  // lowers such frequencies to this value when the job is created.
  const batchSize = form.watch("batch_size");
  const numEpochs = form.watch("num_epochs");
  const maxSteps = form.watch("max_steps");
  const stepsFreq = form.watch("steps_freq");
  const valStepsFreq = form.watch("val_steps_freq");
  const saveInterval = form.watch("save_interval");
  const estimatedTotalSteps = useMemo(() => {
    if (!isCustomDataset || datasetSampled || datasetSampleRows.length === 0) {
      return null;
    }
    const batch = Number(batchSize) > 0 ? Math.floor(Number(batchSize)) : 1;
    const epochs = Number(numEpochs) > 0 ? Math.floor(Number(numEpochs)) : 1;
    let steps =
      Math.max(1, Math.floor(datasetSampleRows.length / batch)) * epochs;
    const cap = Number(maxSteps);
    if (cap > 0) steps = Math.min(steps, Math.floor(cap));
    return Math.max(1, steps);
  }, [
    isCustomDataset,
    datasetSampled,
    datasetSampleRows,
    batchSize,
    numEpochs,
    maxSteps,
  ]);
  const frequencyExceedsRun =
    estimatedTotalSteps !== null &&
    [stepsFreq, valStepsFreq, saveInterval].some(
      (v) => Number(v) > estimatedTotalSteps
    );

  // Estimated token length (template boilerplate included) of each example in
  // the sample, over the mapped columns (or each field's own name when unmapped).
  const sampleTokenLengths = useMemo(() => {
    if (datasetSampleRows.length === 0) return [];
    const columns = templateFields.map(
      (f, i) => (columnMapping[i]?.value ?? "").trim() || f.key
    );
    return estimateRowTokenLengths(datasetSampleRows, (row) => {
      const fields: Record<string, string> = {};
      templateFields.forEach((f, i) => {
        const v = row[columns[i]];
        fields[f.key] = v === null || v === undefined ? "" : String(v);
      });
      return renderTemplatePrompt(selectedTemplate, fields);
    });
  }, [datasetSampleRows, templateFields, columnMapping, selectedTemplate]);

  // How much of the sample the trainer would keep at the configured max_length
  // (examples longer than it are silently dropped). Recomputes as max_length edits.
  const validMaxLength = Number.isFinite(maxLength) && maxLength > 0;
  const sampleTotal = sampleTokenLengths.length;
  const sampleKept = useMemo(() => {
    if (!validMaxLength) return sampleTotal;
    return sampleTokenLengths.filter((len) => len <= maxLength).length;
  }, [sampleTokenLengths, maxLength, validMaxLength, sampleTotal]);

  const sampleDropped = sampleTotal - sampleKept;
  // Rounded, but a partial share never reads as "0%" or "100%" ("<1%" / ">99%").
  const rawDroppedPercent =
    sampleTotal > 0 ? (sampleDropped / sampleTotal) * 100 : 0;
  const droppedPercentLabel =
    sampleDropped > 0 && rawDroppedPercent < 1
      ? "<1"
      : sampleDropped < sampleTotal && rawDroppedPercent > 99
        ? ">99"
        : String(Math.round(rawDroppedPercent));

  const lengthEstimateReady =
    isCustomDataset && sampleTotal > 0 && validMaxLength;
  const lengthWarning = lengthEstimateReady && sampleKept < sampleTotal;
  const lengthAllFit = lengthEstimateReady && sampleKept === sampleTotal;
  // The estimate only covers a leading slice of a large file, so a clean result
  // can't vouch for the rows it never saw.
  const lengthEstimatePartial =
    datasetSampled || datasetSampleRows.length > sampleTotal;

  const onSubmit = async (values: FormValues) => {
    if (!device) {
      addToast({
        variant: "danger",
        content: "Could not determine the fine-tuning device from the catalog.",
      });
      return;
    }
    setSubmitting(true);
    try {
      const isCustom = values.dataset.startsWith(CUSTOM_DATASET_PREFIX);
      const loraTargetModules = values.lora_target_modules
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const params: Parameters<typeof createTrainingJob>[0] = {
        dataset_loader: isCustom ? CUSTOM_DATASET_LOADER : values.dataset,
        device_type: device,
        learning_rate: values.learning_rate,
        batch_size: values.batch_size,
        num_epochs: values.num_epochs,
        dataset_max_sequence_length: values.max_length,
        seed: values.seed,
        lora_alpha: values.lora_alpha,
        lora_r: values.lora_rank,
        max_steps: values.max_steps,
        steps_freq: values.steps_freq,
        val_steps_freq: values.val_steps_freq,
        save_interval: values.save_interval,
      };
      // Omit when blank so the server keeps its own default instead of getting [].
      if (loraTargetModules.length > 0) {
        params.lora_target_modules = loraTargetModules;
      }

      if (isCustom) {
        // Backend stages the named upload into `train_dataset_path`. Uploads are
        // JSON arrays of objects, so `file_type` is "json".
        params.custom_dataset = values.dataset.slice(
          CUSTOM_DATASET_PREFIX.length
        );
        params.file_type = "json";
        params.template = values.template || DEFAULT_TEMPLATE;
        // Map each template field to a column; blanks are omitted so the server
        // falls back to the identically named column.
        const fields =
          DATASET_TEMPLATES.find((t) => t.id === values.template)?.fields ?? [];
        const mapping: Record<string, string> = {};
        fields.forEach((f, i) => {
          const v = (values.column_mapping[i]?.value ?? "").trim();
          if (v) mapping[f.key] = v;
        });
        if (Object.keys(mapping).length > 0) params.column_mapping = mapping;

        // Optional eval/validation split. Shares template + column mapping with
        // the train set; the backend stages it into val_dataset_path.
        if (values.eval_dataset) {
          params.custom_eval_dataset = values.eval_dataset;
        }
      }

      await createTrainingJob(params);
      form.reset();
      onJobCreated();
    } catch (err) {
      console.error("Failed to create training job:", err);
      const detail = (
        err as { response?: { data?: { error?: string; detail?: unknown } } }
      )?.response?.data;
      const message =
        detail?.error ||
        (typeof detail?.detail === "string"
          ? detail.detail
          : detail?.detail
            ? JSON.stringify(detail.detail)
            : undefined);
      addToast({
        variant: "danger",
        content: message
          ? `Failed to create fine-tuning job: ${message}`
          : "Failed to create fine-tuning job",
      });
    } finally {
      setSubmitting(false);
    }
  };

  const errors = form.formState.errors;
  const numberInput = (
    name: keyof FormValues,
    label: string,
    extra: {
      step?: string;
      min?: number;
      max?: number;
      placeholder?: string;
    } = {}
  ) => (
    <Field label={label} error={errors[name]?.message as string | undefined}>
      <TextInput
        type="number"
        aria-label={label}
        variant={errors[name] ? "error" : "default"}
        {...extra}
        {...form.register(name as never)}
      />
    </Field>
  );

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title="New Fine-tuning Job"
      description="Configure fine-tuning parameters and submit a fine-tuning job."
      width={760}
      dismissible={!isFineTuneTour && !submitting}
      className="text-left"
    >
      <form onSubmit={form.handleSubmit(onSubmit)} noValidate>
        {/* scrolls once the modal would outgrow the viewport; spans the
            modal's full width so the scrollbar sits at its edge */}
        <div className="-mx-vesper-6 px-vesper-6 overflow-y-auto max-h-[calc(90vh-14rem)]">
          <div className="flex flex-col gap-vesper-8 pt-vesper-2 pb-vesper-2">
            {/* Model & Dataset */}
            <div className="grid grid-cols-1 gap-vesper-4 sm:grid-cols-2">
              <div data-tour="training-dialog-model">
                <Field label="Model" error={errors.model?.message}>
                  <Controller
                    control={form.control}
                    name="model"
                    render={({ field }) => (
                      <Select
                        aria-label="Model"
                        placeholder={
                          catalogLoading ? "Loading..." : "Select model"
                        }
                        disabled={catalogLoading}
                        variant={errors.model ? "error" : "default"}
                        options={catalog.map((entry) => ({
                          value: entry.id,
                          label: entry.name,
                        }))}
                        value={field.value || null}
                        onValueChange={(value) => field.onChange(value ?? "")}
                      />
                    )}
                  />
                </Field>
              </div>

              <div data-tour="training-dialog-dataset">
                <Field label="Dataset" error={errors.dataset?.message}>
                  <Controller
                    control={form.control}
                    name="dataset"
                    render={({ field }) => (
                      <Select
                        aria-label="Dataset"
                        placeholder={
                          !selectedModel
                            ? "Select a model first"
                            : catalogLoading
                              ? "Loading..."
                              : "Select dataset"
                        }
                        disabled={catalogLoading || !selectedModel}
                        variant={errors.dataset ? "error" : "default"}
                        options={[
                          ...datasets.map((entry) => ({
                            value: entry.id,
                            label: entry.name,
                          })),
                          ...customDatasets.map((ds) => ({
                            value: `${CUSTOM_DATASET_PREFIX}${ds.id}`,
                            label: `${ds.name} (custom)`,
                          })),
                        ]}
                        value={field.value || null}
                        onValueChange={(value) => field.onChange(value ?? "")}
                      />
                    )}
                  />
                </Field>
              </div>
            </div>

            {/* Custom dataset options (only for user-uploaded datasets) */}
            {isCustomDataset && (
              <div className="flex flex-col gap-vesper-4 rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-secondary p-vesper-4">
                <div className="flex flex-col gap-vesper-1">
                  <Typography
                    as="h3"
                    variant="label-md"
                    className="text-vesper-text-primary"
                  >
                    Custom Dataset
                  </Typography>
                  <Typography
                    variant="copy-xs"
                    className="text-vesper-text-secondary"
                  >
                    Choose how the fine-tuning server formats your data.
                  </Typography>
                </div>
                <div className="grid grid-cols-1 gap-vesper-4 sm:grid-cols-2">
                  <Field
                    label="Evaluation Dataset"
                    optional
                    hint="Runs validation during training (needs Validation Freq > 0). Must share the same columns as the train set."
                    error={errors.eval_dataset?.message}
                  >
                    <Controller
                      control={form.control}
                      name="eval_dataset"
                      render={({ field }) => (
                        <Select
                          aria-label="Evaluation Dataset"
                          placeholder="None"
                          options={[
                            { value: EVAL_DATASET_NONE, label: "None" },
                            ...evalDatasetOptions.map((ds) => ({
                              value: ds.id,
                              label: ds.name,
                            })),
                          ]}
                          value={field.value || EVAL_DATASET_NONE}
                          onValueChange={(value) =>
                            field.onChange(
                              !value || value === EVAL_DATASET_NONE ? "" : value
                            )
                          }
                        />
                      )}
                    />
                  </Field>
                  <Field
                    label="Prompt Template"
                    error={errors.template?.message}
                  >
                    <Controller
                      control={form.control}
                      name="template"
                      render={({ field }) => (
                        <Select
                          aria-label="Prompt Template"
                          placeholder="Select template"
                          options={DATASET_TEMPLATES.map((t) => ({
                            value: t.id,
                            label: t.label,
                          }))}
                          value={field.value || null}
                          onValueChange={(value) => field.onChange(value ?? "")}
                        />
                      )}
                    />
                  </Field>
                </div>

                <div className="flex flex-col gap-vesper-3">
                  <div className="flex flex-col gap-vesper-1">
                    <Typography
                      variant="label-sm"
                      className="text-vesper-text-secondary"
                    >
                      Column Mapping
                      <span className="text-vesper-text-tertiary">
                        {" "}
                        (optional)
                      </span>
                    </Typography>
                    <Typography
                      variant="copy-xs"
                      className="text-vesper-text-tertiary"
                    >
                      Map each template field to a column in your dataset.
                      Detected columns are filled in automatically
                      {datasetColumns.length > 0 && (
                        <>
                          {" "}
                          (found:{" "}
                          <span className="font-vesper-mono">
                            {datasetColumns.join(", ")}
                          </span>
                          )
                        </>
                      )}
                      .
                    </Typography>
                  </div>
                  {unresolvedRequiredFields.length > 0 && (
                    <Admonition variant="warning" size="sm" subtle>
                      No dataset column found for{" "}
                      <strong>{unresolvedRequiredFields.join(", ")}</strong>.
                      Enter the column name(s) below or the job will fail to
                      start.
                    </Admonition>
                  )}
                  {templateFields.map((f, index) => (
                    <div
                      key={f.key}
                      className="grid grid-cols-[9rem_auto_minmax(0,1fr)] items-center gap-vesper-3"
                    >
                      <Typography
                        as="span"
                        variant="copy-sm"
                        className="text-vesper-text-primary"
                      >
                        {f.key}
                        {f.required ? (
                          <span className="text-vesper-text-error"> *</span>
                        ) : (
                          <span className="text-vesper-text-tertiary">
                            {" "}
                            (optional)
                          </span>
                        )}
                      </Typography>
                      <span aria-hidden className="text-vesper-text-tertiary">
                        →
                      </span>
                      <TextInput
                        aria-label={`Dataset column for the "${f.key}" field`}
                        placeholder={`your column (defaults to "${f.key}")`}
                        {...form.register(`column_mapping.${index}.value`)}
                      />
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Hyperparameters */}
            <Section
              title="Hyperparameters"
              data-tour="training-dialog-hyperparameters"
            >
              <div className="grid grid-cols-2 gap-vesper-4 sm:grid-cols-4">
                {numberInput("learning_rate", "Learning Rate", { step: "any" })}
                {numberInput("batch_size", "Batch Size")}
                {numberInput("num_epochs", "Epochs")}
                {numberInput("max_length", "Sequence Length")}
              </div>

              {lengthWarning && (
                <div className="flex flex-col gap-vesper-2">
                  <Admonition variant="warning" size="sm" subtle>
                    At a Sequence Length of <strong>{maxLength}</strong>,{" "}
                    {sampleDropped} of {sampleTotal}{" "}
                    {lengthEstimatePartial ? "sampled " : ""}
                    {sampleTotal === 1 ? "example" : "examples"} (
                    <strong>{droppedPercentLabel}%</strong>){" "}
                    {sampleDropped === 1 ? "is" : "are"} longer than the limit
                    and would be silently dropped from training (estimated,
                    template included).{" "}
                    {sampleKept === 0
                      ? "Every sampled example exceeds the limit, so fine-tuning would fail with an empty dataset."
                      : "Raise Sequence Length to include them."}
                  </Admonition>
                  <Admonition variant="info" size="sm" subtle>
                    Raising Sequence Length increases memory use — you may need
                    to lower Batch Size to avoid out-of-memory (OOM) errors.
                  </Admonition>
                </div>
              )}

              {lengthAllFit && (
                <Admonition variant="success" size="sm" subtle>
                  At a Sequence Length of <strong>{maxLength}</strong>,{" "}
                  {lengthEstimatePartial
                    ? `all ${sampleTotal} sampled examples fit (estimated from the start of the file, template included). Longer examples later in the file would still be dropped.`
                    : "all examples fit and would be used for training (estimated, template included)."}
                </Admonition>
              )}

              <div className="grid grid-cols-2 gap-vesper-4 sm:grid-cols-4">
                {numberInput("seed", "Seed", {
                  min: 0,
                  max: MAX_TRAINING_SEED - 1,
                  step: "1",
                })}
              </div>

              {seedChanged && (
                <Admonition variant="info" size="sm" subtle>
                  The seed only applies on the host side. The Tenstorrent device
                  RNG is not seeded, so runs may not be fully reproducible.
                </Admonition>
              )}
            </Section>

            {/* LoRA Config */}
            <Section
              title="LoRA Configuration"
              data-tour="training-dialog-lora"
            >
              <div className="grid grid-cols-1 gap-vesper-4 sm:grid-cols-3">
                {numberInput("lora_rank", "Rank")}
                {numberInput("lora_alpha", "Alpha")}
                <Field
                  label="Target Modules"
                  error={errors.lora_target_modules?.message}
                >
                  <TextInput
                    aria-label="Target Modules"
                    placeholder="q_proj,v_proj"
                    {...form.register("lora_target_modules")}
                  />
                </Field>
              </div>
            </Section>

            {/* Validation & Checkpointing */}
            <Section title="Validation & Checkpointing">
              <div className="grid grid-cols-2 gap-vesper-4 sm:grid-cols-4">
                {numberInput("steps_freq", "Logging Freq (steps)")}
                {numberInput("val_steps_freq", "Validation Freq (steps)", {
                  placeholder: "0 = no validation",
                })}
                {numberInput("save_interval", "Checkpoint Interval (steps)", {
                  placeholder: "0 = end only",
                })}
                {numberInput("max_steps", "Max Steps", {
                  placeholder: "0 = unlimited",
                })}
              </div>

              {frequencyExceedsRun && (
                <Admonition variant="info" size="sm" subtle>
                  This dataset trains for about{" "}
                  <strong>
                    {estimatedTotalSteps} step
                    {estimatedTotalSteps === 1 ? "" : "s"}
                  </strong>{" "}
                  at the current Batch Size and Epochs. Frequencies above that
                  would never fire, so they are lowered to{" "}
                  <strong>{estimatedTotalSteps}</strong> when the job starts so
                  metrics and a checkpoint are still recorded.
                </Admonition>
              )}
            </Section>
          </div>
        </div>

        <div className="flex justify-end gap-vesper-6 pt-vesper-6">
          <Button
            type="button"
            size="lg"
            variant="tertiary"
            onClick={() => onOpenChange(false)}
            disabled={submitting}
          >
            Cancel
          </Button>
          <Button
            type="submit"
            size="lg"
            disabled={submitting}
            iconLeft={submitting && <Spinner className="animate-spin" />}
            data-tour="training-dialog-submit"
          >
            Start Fine-tuning
          </Button>
        </div>
      </form>
    </Modal>
  );
}
