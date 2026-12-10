import { forwardRef, useEffect, useImperativeHandle, useState } from "react";

import { Stack, TextField } from "@mui/material";

export interface TruecallerNumberFormValues {
    number: string;
    group: string;
}

export interface TruecallerNumberFormHandle {
    submit: () => void;
}

interface Props {
    defaultValues: TruecallerNumberFormValues;
    onValidSubmit: (values: TruecallerNumberFormValues) => void;
}

// 7-15 digits, optional leading "+", with spaces / dashes / brackets allowed.
const NUMBER_RE = /^\+?[\d\s\-().]{7,20}$/;

const TruecallerNumberForm = forwardRef<TruecallerNumberFormHandle, Props>(
    ({ defaultValues, onValidSubmit }, ref) => {
        const [number, setNumber] = useState(defaultValues.number);
        const [group, setGroup] = useState(defaultValues.group);
        const [touched, setTouched] = useState(false);

        useEffect(() => {
            setNumber(defaultValues.number);
            setGroup(defaultValues.group);
            setTouched(false);
        }, [defaultValues]);

        const numberError = touched && !NUMBER_RE.test(number.trim());

        function submit() {
            setTouched(true);
            if (!NUMBER_RE.test(number.trim())) return;
            onValidSubmit({
                number: number.trim(),
                group: group.trim() || "general",
            });
        }

        useImperativeHandle(ref, () => ({ submit }));

        return (
            <Stack spacing={2} sx={{ pt: 1, minWidth: { xs: "100%", sm: 360 } }}>
                <TextField
                    autoFocus
                    label="Phone number"
                    value={number}
                    onChange={(e) => setNumber(e.target.value)}
                    error={numberError}
                    helperText={
                        numberError
                            ? "Enter a valid phone number"
                            : "Use the country code, e.g. +91 98765 43210. Numbers without one are treated as Indian (+91)."
                    }
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
                <TextField
                    label="Category"
                    value={group}
                    onChange={(e) => setGroup(e.target.value)}
                    helperText="Used to group numbers (e.g. general, watchlist)"
                    onKeyDown={(e) => e.key === "Enter" && submit()}
                    fullWidth
                />
            </Stack>
        );
    },
);

export default TruecallerNumberForm;
