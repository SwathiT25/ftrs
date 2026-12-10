import {
    forwardRef,
    useEffect,
    useImperativeHandle,
} from "react";

import {
    Alert,
    FormControlLabel,
    MenuItem,
    Stack,
    Switch,
    TextField,
} from "@mui/material";

import { Controller, useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

import type { UserRole } from "../../types/user";

export interface UserFormValues {

    email: string;

    name: string;

    password: string;

    role: UserRole;

    is_active: boolean;

}

export interface UserFormHandle {

    submit: () => void;

}

interface Props {

    mode: "create" | "edit";

    defaultValues: UserFormValues;

    disableRoleAndActive?: boolean;

    onValidSubmit: (values: UserFormValues) => void;

}

const createSchema = z.object({

    email: z.email("Enter a valid email address."),

    name: z.string().min(1, "Name is required."),

    password: z.string().min(8, "Password must be at least 8 characters."),

    role: z.enum(["admin", "user"]),

    is_active: z.boolean(),

});

const editSchema = z.object({

    email: z.string(),

    name: z.string().min(1, "Name is required."),

    password: z.string(),

    role: z.enum(["admin", "user"]),

    is_active: z.boolean(),

});

const UserForm = forwardRef<UserFormHandle, Props>(function UserForm({

    mode,
    defaultValues,
    disableRoleAndActive = false,
    onValidSubmit,

}, ref) {

    const {
        register,
        control,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<UserFormValues>({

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
                label="Name"
                fullWidth
                {...register("name")}
                error={!!errors.name}
                helperText={errors.name?.message}
            />

            <TextField
                label="Email"
                fullWidth
                disabled={mode === "edit"}
                {...register("email")}
                error={!!errors.email}
                helperText={errors.email?.message}
            />

            {mode === "create" && (

                <TextField
                    label="Password"
                    type="password"
                    fullWidth
                    {...register("password")}
                    error={!!errors.password}
                    helperText={errors.password?.message}
                />

            )}

            <Controller
                name="role"
                control={control}
                render={({ field }) => (

                    <TextField
                        select
                        label="Role"
                        fullWidth
                        disabled={disableRoleAndActive}
                        {...field}
                    >

                        <MenuItem value="user">User</MenuItem>

                        <MenuItem value="admin">Admin</MenuItem>

                    </TextField>

                )}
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
                                    disabled={disableRoleAndActive}
                                    onChange={(e) => field.onChange(e.target.checked)}
                                />

                            }
                            label="Active"
                        />

                    )}
                />

            )}

            {disableRoleAndActive && (

                <Alert severity="info">

                    You cannot change your own role or active status.

                </Alert>

            )}

        </Stack>

    );

});

export default UserForm;
