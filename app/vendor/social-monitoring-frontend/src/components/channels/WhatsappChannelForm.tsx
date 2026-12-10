import {
    forwardRef,
    useEffect,
    useImperativeHandle,
} from "react";

import {
    Stack,
    TextField,
    Typography,
} from "@mui/material";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

export interface WhatsappChannelFormValues {

    name: string;

}

export interface WhatsappChannelFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: WhatsappChannelFormValues;

    onValidSubmit: (values: WhatsappChannelFormValues) => void;

}

const schema = z.object({

    name: z.string().trim().min(1, "Channel name is required."),

});

const WhatsappChannelForm = forwardRef<WhatsappChannelFormHandle, Props>(function WhatsappChannelForm({

    defaultValues,
    onValidSubmit,

}, ref) {

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<WhatsappChannelFormValues>({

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
                label="Channel Name"
                fullWidth
                autoFocus
                placeholder="e.g. BBC News"
                {...register("name")}
                error={!!errors.name}
                helperText={errors.name?.message}
            />

            <Typography
                variant="caption"
                color="text.secondary"
            >
                Must match the WhatsApp Channel's display name exactly —
                the scraper searches for this name inside WhatsApp Web.
            </Typography>

        </Stack>

    );

});

export default WhatsappChannelForm;
