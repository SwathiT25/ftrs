import {
    useMemo,
    useRef,
    useState,
} from "react";

import {
    useMutation,
    useQueryClient,
} from "@tanstack/react-query";

import {
    Button,
    Stack,
    TextField,
} from "@mui/material";

import AddRoundedIcon from "@mui/icons-material/AddRounded";

import PageHeader from "../../components/common/PageHeader/PageHeader";
import AppDialog from "../../components/common/AppDialog/AppDialog";
import AppSnackbar from "../../components/common/AppSnackbar/AppSnackbar";

import { useSnackbar } from "../../hooks/useSnackbar";
import { useAuth } from "../../context/AuthContext";

import UserTable from "../../components/users/UserTable";
import UserForm, {
    type UserFormHandle,
    type UserFormValues,
} from "../../components/users/UserForm";

import {
    createUser,
    updateUser,
    resetUserPassword,
} from "../../services/users";

import type { User } from "../../types/user";

export default function SettingsUsersPage() {

    const { user: currentUser } = useAuth();
    const queryClient = useQueryClient();
    const snackbar = useSnackbar();

    const [formOpen, setFormOpen] = useState(false);
    const [formMode, setFormMode] = useState<"create" | "edit">("create");
    const [selectedUser, setSelectedUser] = useState<User | null>(null);

    const [resetOpen, setResetOpen] = useState(false);
    const [newPassword, setNewPassword] = useState("");

    const formRef = useRef<UserFormHandle>(null);

    const defaultValues = useMemo<UserFormValues>(() => {

        if (selectedUser) {

            return {
                email: selectedUser.email,
                name: selectedUser.name,
                password: "",
                role: selectedUser.role,
                is_active: selectedUser.is_active,
            };

        }

        return {
            email: "",
            name: "",
            password: "",
            role: "user",
            is_active: true,
        };

    }, [selectedUser]);

    const createMutation = useMutation({

        mutationFn: (values: UserFormValues) =>

            createUser({
                email: values.email,
                name: values.name,
                password: values.password,
                role: values.role,
            }),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["users"] });

            setFormOpen(false);

            snackbar.showSnackbar("User created successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to create user.", "error");

        },

    });

    const updateMutation = useMutation({

        mutationFn: (values: UserFormValues) =>

            updateUser(selectedUser!.id, {
                name: values.name,
                role: values.role,
                is_active: values.is_active,
            }),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["users"] });

            setFormOpen(false);

            setSelectedUser(null);

            snackbar.showSnackbar("User updated successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to update user.", "error");

        },

    });

    const toggleActiveMutation = useMutation({

        mutationFn: (row: User) =>

            updateUser(row.id, { is_active: !row.is_active }),

        onSuccess: async () => {

            await queryClient.invalidateQueries({ queryKey: ["users"] });

            snackbar.showSnackbar("User updated successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to update user.", "error");

        },

    });

    const resetMutation = useMutation({

        mutationFn: () =>

            resetUserPassword(selectedUser!.id, newPassword),

        onSuccess: () => {

            setResetOpen(false);

            setNewPassword("");

            setSelectedUser(null);

            snackbar.showSnackbar("Password reset successfully.");

        },

        onError: () => {

            snackbar.showSnackbar("Unable to reset password.", "error");

        },

    });

    function handleFormSubmit(values: UserFormValues) {

        if (formMode === "create") {

            createMutation.mutate(values);

        }
        else {

            updateMutation.mutate(values);

        }

    }

    return (

        <Stack spacing={3}>

            <PageHeader

                title="Users"

                subtitle="Manage dashboard accounts and roles"

                actions={

                    <Button

                        variant="contained"

                        startIcon={<AddRoundedIcon />}

                        onClick={() => {

                            setSelectedUser(null);

                            setFormMode("create");

                            setFormOpen(true);

                        }}

                    >

                        Add User

                    </Button>

                }

            />

            <UserTable

                currentUserId={currentUser?.id}

                onEdit={(row) => {

                    setSelectedUser(row);

                    setFormMode("edit");

                    setFormOpen(true);

                }}

                onResetPassword={(row) => {

                    setSelectedUser(row);

                    setNewPassword("");

                    setResetOpen(true);

                }}

                onToggleActive={(row) => {

                    toggleActiveMutation.mutate(row);

                }}

            />

            <AppDialog

                open={formOpen}

                title={formMode === "create" ? "Add User" : "Edit User"}

                submitText={formMode === "create" ? "Add" : "Save Changes"}

                onClose={() => {

                    setFormOpen(false);

                    setSelectedUser(null);

                }}

                onSubmit={() => formRef.current?.submit()}

                loading={createMutation.isPending || updateMutation.isPending}

            >

                <UserForm

                    ref={formRef}

                    mode={formMode}

                    defaultValues={defaultValues}

                    disableRoleAndActive={formMode === "edit" && selectedUser?.id === currentUser?.id}

                    onValidSubmit={handleFormSubmit}

                />

            </AppDialog>

            <AppDialog

                open={resetOpen}

                title="Reset Password"

                submitText="Reset Password"

                onClose={() => {

                    setResetOpen(false);

                    setNewPassword("");

                    setSelectedUser(null);

                }}

                onSubmit={() => resetMutation.mutate()}

                loading={resetMutation.isPending}

                submitDisabled={newPassword.trim().length < 8}

            >

                <TextField

                    label="New Password"

                    type="password"

                    fullWidth

                    value={newPassword}

                    onChange={(e) => setNewPassword(e.target.value)}

                    helperText="Minimum 8 characters."

                />

            </AppDialog>

            <AppSnackbar

                open={snackbar.open}

                message={snackbar.message}

                severity={snackbar.severity}

                onClose={() => snackbar.setOpen(false)}

            />

        </Stack>

    );

}
