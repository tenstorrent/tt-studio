// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { getSettings, SettingsResponse } from "@/src/api/settingsApi";
import { OnboardingContext } from "./context";
import { StartOnboarding } from "./components/start-onboarding";
import { AddHFToken } from "./components/add-hf-token";
import { CheckHFAccess } from "./components/check-hf-access";
import { FinishOnboarding } from "./components/finish-onboarding";

const steps = [StartOnboarding, AddHFToken, CheckHFAccess, FinishOnboarding];

export default function WelcomePage() {
  const numSteps = steps.length;
  const [step, setStep] = useState(0);
  const [hfToken, setHfToken] = useState("");

  const {
    data: settings,
    isFetchedAfterMount,
    isError,
  } = useQuery<SettingsResponse>({
    queryKey: ["settings"],
    queryFn: getSettings,
  });

  // Onboarding is for a setup that isn't complete yet; once it is, there's
  // nothing here to do. Decided once, from a fresh read as the page opens:
  // saving the HF token part way through completes the setup too, and that
  // mustn't send the user away before the last steps.
  const [alreadySetUp, setAlreadySetUp] = useState<boolean | null>(null);
  useEffect(() => {
    if (alreadySetUp !== null) return;
    if (isFetchedAfterMount && settings) {
      setAlreadySetUp(settings.setup_complete);
    } else if (isError) {
      // can't tell; let the user go through it
      setAlreadySetUp(false);
    }
  }, [alreadySetUp, isFetchedAfterMount, isError, settings]);

  // Pre-fill the secrets form once with the values already stored on the
  // server (user_config.env or the .env fallback) so they are visible and
  // editable in place rather than hidden behind a masked placeholder.
  const prefilled = useRef(false);
  useEffect(() => {
    if (!settings || prefilled.current) return;
    prefilled.current = true;
    setHfToken(settings.hf_token.value ?? "");
  }, [settings]);

  const nextStep = useCallback(
    () => setStep((curr) => Math.min(curr + 1, numSteps - 1)),
    [numSteps]
  );

  const prevStep = useCallback(
    () => setStep((curr) => Math.max(curr - 1, 0)),
    []
  );

  if (alreadySetUp === null) return null;
  if (alreadySetUp) return <Navigate to="/" replace />;

  const Component = steps[step];

  return (
    <OnboardingContext.Provider
      value={{
        hfToken,
        setHfToken,
        numSteps,
        nextStep,
        prevStep,
        step,
        settings,
      }}
    >
      <div className="w-full min-h-full flex items-center justify-center p-vesper-6">
        <div className="w-full max-w-md rounded-vesper-3 bg-vesper-background-primary border border-vesper-border-secondary">
          <Component />
        </div>
      </div>
    </OnboardingContext.Provider>
  );
}
