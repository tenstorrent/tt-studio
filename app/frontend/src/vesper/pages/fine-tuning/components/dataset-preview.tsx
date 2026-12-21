// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useState } from "react";
import {
  TabPanel,
  TabsList,
  TabsRoot,
  TabTrigger,
} from "@tenstorrent/vesper/tabs";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  formatCellValue,
  type DatasetPreview as DatasetPreviewData,
} from "@/src/components/training/datasetPreview";

/** The first rows of a dataset, as a table of its columns or as raw JSON. */
export function DatasetPreview({
  preview,
  maxRows = 5,
}: {
  preview: DatasetPreviewData;
  /** How many rows to show */
  maxRows?: number;
}) {
  const [view, setView] = useState("table");
  const sampleRows = useMemo(
    () => preview.rows.slice(0, maxRows),
    [preview.rows, maxRows]
  );
  const shownCount = sampleRows.length;

  return (
    <TabsRoot
      variant="secondary"
      value={view}
      onValueChange={setView}
      className="flex flex-col gap-vesper-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-vesper-4">
        <Typography variant="copy-xs" className="text-vesper-text-secondary">
          {preview.sampled
            ? `Previewing the first ${shownCount.toLocaleString()} rows sampled from a large file · ${preview.columns.length.toLocaleString()} columns`
            : `Showing ${shownCount.toLocaleString()} of ${preview.totalRows.toLocaleString()} rows · ${preview.columns.length.toLocaleString()} columns`}
        </Typography>
        <TabsList>
          <TabTrigger value="table">Table</TabTrigger>
          <TabTrigger value="json">JSON</TabTrigger>
        </TabsList>
      </div>
      <TabPanel value="table">
        <div className="max-h-96 overflow-auto rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary">
          <table className="w-full border-collapse text-left">
            <thead className="sticky top-0 z-10 bg-vesper-background-secondary">
              <tr>
                {preview.columns.map((column) => (
                  <th
                    key={column}
                    scope="col"
                    className="whitespace-nowrap border-b border-vesper-border-secondary px-vesper-3 py-vesper-2 text-left font-normal"
                  >
                    <Typography
                      as="span"
                      variant="label-xs-mono"
                      className="text-vesper-text-secondary"
                    >
                      {column}
                    </Typography>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sampleRows.map((row, index) => (
                <tr
                  key={index}
                  className="odd:bg-vesper-tint-neutral-100 align-top"
                >
                  {preview.columns.map((column) => {
                    const text = formatCellValue(row[column]);
                    return (
                      <td
                        key={column}
                        className="max-w-xs px-vesper-3 py-vesper-2"
                        title={text}
                      >
                        <Typography
                          as="span"
                          variant="copy-xs"
                          className="line-clamp-3 whitespace-pre-wrap break-words text-vesper-text-primary"
                        >
                          {text}
                        </Typography>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </TabPanel>
      <TabPanel value="json">
        <pre className="max-h-96 overflow-auto rounded-vesper-2 border border-vesper-border-secondary bg-vesper-tint-neutral-200 p-vesper-4 text-left font-vesper-mono text-xs leading-vesper-relaxed text-vesper-text-secondary">
          <code>{JSON.stringify(sampleRows, null, 2)}</code>
        </pre>
      </TabPanel>
    </TabsRoot>
  );
}
