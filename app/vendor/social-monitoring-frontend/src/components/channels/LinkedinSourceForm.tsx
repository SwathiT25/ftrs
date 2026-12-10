import {
    forwardRef,
    useEffect,
    useImperativeHandle,
} from "react";

import {
    Stack,
    TextField,
} from "@mui/material";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

export interface LinkedinSourceFormValues {

    name: string;

    url: string;

}

export interface LinkedinSourceFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: LinkedinSourceFormValues;

    onValidSubmit: (values: LinkedinSourceFormValues) => void;

}

const schema = z.object({

    name: z.string().trim().min(1, "Source name is required."),

    url: z.url("Enter a valid LinkedIn URL."),

});

const LinkedinSourceForm = forwardRef<LinkedinSourceFormHandle, Props>(function LinkedinSourceForm({

    defaultValues,
    onValidSubmit,

}, ref) {

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<LinkedinSourceFormValues>({

        resolver: zodResolver(schema),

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
                label="Source Name"
                fullWidth
                {...register("name")}
                error={!!errors.name}
                helperText={errors.name?.message}
            />

            <TextField
                label="LinkedIn URL"
                fullWidth
                {...register("url")}
                error={!!errors.url}
                helperText={errors.url?.message}
            />

        </Stack>

    );

});

export default LinkedinSourceForm;
