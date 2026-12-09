// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useState, type ReactNode } from "react";
import {
  TabPanel,
  TabsList,
  TabsRoot,
  TabTrigger,
} from "@tenstorrent/vesper/tabs";
import { Bug, Link, Lock, Server, Shield } from "@tenstorrent/vesper/icons";
import { Keys } from "./components/keys";
import { ApiKeys } from "./components/api-keys";
import { BugReport } from "./components/bug-report";
import { ServingBackend } from "./components/serving-backend";
import { PairDevice } from "./components/pair-device";

const TAB_ITEMS: {
  label: string;
  value: string;
  icon: ReactNode;
  content: ReactNode;
}[] = [
  {
    label: "Keys",
    value: "keys",
    icon: <Lock />,
    content: <Keys />,
  },
  {
    label: "API keys",
    value: "api-keys",
    icon: <Shield />,
    content: <ApiKeys />,
  },
  {
    label: "Report a Bug",
    value: "report-a-bug",
    icon: <Bug />,
    content: <BugReport />,
  },
  {
    label: "Serving Backend",
    value: "serving-backend",
    icon: <Server />,
    content: <ServingBackend />,
  },
  {
    label: "Pair a device",
    value: "pair-device",
    icon: <Link />,
    content: <PairDevice />,
  },
];

const DEFAULT_TAB = TAB_ITEMS[0].value;

export default function SettingsPage() {
  const [activeTab, setActiveTab] = useState(DEFAULT_TAB);

  return (
    <div className="px-vesper-4 py-vesper-16 w-full max-w-xl mx-auto text-left">
      <TabsRoot value={activeTab} onValueChange={setActiveTab}>
        <TabsList>
          {TAB_ITEMS.map((item) => (
            <TabTrigger key={item.value} value={item.value} icon={item.icon}>
              {item.label}
            </TabTrigger>
          ))}
        </TabsList>
        {TAB_ITEMS.map((item) => (
          <TabPanel key={item.value} value={item.value}>
            {item.content}
          </TabPanel>
        ))}
      </TabsRoot>
    </div>
  );
}
