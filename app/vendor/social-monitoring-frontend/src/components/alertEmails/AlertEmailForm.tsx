import {
    forwardRef,
    useEffect,
    useImperativeHandle,
} from "react";

import {
    FormControlLabel,
    Stack,
    Switch,
    TextField,
} from "@mui/material";

import { Controller, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

export interface AlertEmailFormValues {

    email: string;

    label: string;

    is_active: boolean;

}

export interface AlertEmailFormHandle {

    submit: () => void;

}

interface Props {

    mode: "create" | "edit";

    defaultValues: AlertEmailFormValues;

    onValidSubmit: (values: AlertEmailFormValues) => void;

}

const createSchema = z.object({

    email: z.email("Enter a valid email address."),

    label: z.string(),

    is_active: z.boolean(),

});

const editSchema = z.object({

    email: z.string(),

    label: z.string(),

    is_active: z.boolean(),

});

const AlertEmailForm = forwardRef<AlertEmailFormHandle, Props>(function AlertEmailForm({

    mode,
    defaultValues,
    onValidSubmit,

}, ref) {

    const {
        register,
        control,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<AlertEmailFormValues>({

        resolver: zodResolver(mode === "create" ? createSchema : editSchema),

        defaultValues,

    });

    useEffect(() => {

        reset(defaultValues);

    }, [defaultValues, reset]);

    useImperativeHandle(ref, () => ({

        submit: () => {

            void handleSubmit(onValidSubmit)();

        },

    }));

    return (

        <Stack spacing={2}>

            <TextField
                label="Email"
                fullWidth
                disabled={mode === "edit"}
                {...register("email")}
                error={!!errors.email}
                helperText={errors.email?.message}
            />

            <TextField
                label="Label"
                fullWidth
                {...register("label")}
                error={!!errors.label}
                helperText={errors.label?.message}
            />

            {mode === "edit" && (

                <Controller
                    name="is_active"
                    control={control}
                    render={({ field }) => (

                        <FormControlLabel
                            control={

                                <Switch
                                    checked={field.value}
                                    onChange={(e) => field.onChange(e.target.checked)}
                                />

                            }
                            label="Active"
                        />

                    )}
                />

            )}

        </Stack>

    );

});

export default AlertEmailForm;
